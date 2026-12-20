# NextGIS Connect
# Copyright (C) 2026  NextGIS
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or any
# later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, see <https://www.gnu.org/licenses/>.

import shutil
import sqlite3
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFields,
    QgsPathResolver,
    QgsProject,
    QgsProviderRegistry,
    QgsReadWriteContext,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QDir

from nextgis_connect.features.synchronization.infrastructure.storage.cache_maintenance_service import (
    CacheMaintenanceService,
)
from nextgis_connect.features.synchronization.infrastructure.storage.detached_storage_service import (
    DetachedStorageService,
)
from nextgis_connect.legacy.detached_editing.container.path_preprocessor import (
    DetachedEditingPathPreprocessor,
)
from nextgis_connect.legacy.detached_editing.utils import (
    container_changes,
    container_metadata,
    is_ngw_container,
)
from nextgis_connect.legacy.ngw_connection import NgwConnection
from nextgis_connect.legacy.settings.ng_connect_settings import (
    NgConnectSettings,
)
from nextgis_connect.platform.filesystem import cp
from nextgis_connect.platform.qgis.compat import WkbType
from tests.detached_editing.utils import (
    copy_legacy_36_points_container,
    mark_container_changed,
    mock_container,
    set_container_connection_metadata,
    set_container_version,
)
from tests.ng_connect_testcase import (
    NgConnectTestCase,
    TestConnection,
    TestData,
)


class TestPathPreprocessor(NgConnectTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._path_preprocessor = DetachedEditingPathPreprocessor()
        self._path_preprocessor_id = QgsPathResolver.setPathPreprocessor(
            self._path_preprocessor  # type: ignore
        )

        self._error_mock = MagicMock()
        self._path_preprocessor.error_occurred.connect(self._error_mock)

        self.cache_directory = self.create_temp_dir("-Cache")
        CacheMaintenanceService().cache_directory = str(self.cache_directory)

        self.project_directory = self.create_temp_dir("-Project")
        project = QgsProject.instance()
        project.write(f"{self.project_directory}/project.qgs")

    def tearDown(self) -> None:
        QgsPathResolver.removePathPreprocessor(self._path_preprocessor_id)
        del self._path_preprocessor
        shutil.rmtree(str(self.cache_directory))
        super().tearDown()

    def _assert_error_emitted(self) -> None:
        QgsApplication.instance().processEvents()
        self._error_mock.assert_called()

    def _assert_no_error_emitted(self) -> None:
        QgsApplication.instance().processEvents()
        self._error_mock.assert_not_called()

    def test_gdal_resolves_missing_cog_auth_for_same_server(self) -> None:
        server = "https://example.nextgis.com"
        source = f"/vsicurl/{server}/api/resource/47184/cog authcfg='old1234'"
        connection = NgwConnection("local", "Local", server + "/", "new1234")
        module = "nextgis_connect.legacy.detached_editing.container.path_preprocessor"
        context = QgsReadWriteContext()
        context.setPathResolver(
            QgsPathResolver(QgsProject.instance().fileName())
        )
        gdal = QgsProviderRegistry.instance().providerMetadata("gdal")
        with patch(f"{module}.NgwConnectionsManager") as manager, patch(
            f"{module}.QgsApplication"
        ) as app, patch(
            "nextgis_connect.legacy.ngw_connection.domain.connection.QgsApplication"
        ) as auth_app:
            auth_app.authManager().configAuthMethodKey.return_value = "Basic"
            manager.return_value.connections = [connection]
            configs = {"new1234": MagicMock()}
            app.authManager().availableAuthMethodConfigs.return_value = configs
            resolved = gdal.relativeToAbsoluteUri(source, context)
            self.assertEqual(resolved, source.replace("old1234", "new1234"))
            for other in (
                source.replace(server, server + ".invalid"),
                source.replace("https:", "http:"),
                source.replace("/cog", "/geojson"),
                source.split(" authcfg")[0],
            ):
                self.assertEqual(self._path_preprocessor(other), other)
            configs["old1234"] = MagicMock()
            self.assertEqual(self._path_preprocessor(source), source)
            del configs["old1234"]
            configs["new5678"] = MagicMock()
            manager.return_value.connections.append(
                NgwConnection("second", "Other", server, "new5678")
            )
            self.assertEqual(self._path_preprocessor(source), source)
        self._assert_no_error_emitted()

    def test_not_a_container(self) -> None:
        with self.subTest("WMS"):
            wms_source = "crs=EPSG:3857&format=image/png&layers=ngw_id_7063&styles=&url=https://demo.nextgis.com/api/resource/7835/wms"
            self.assertEqual(
                QgsPathResolver().readPath(wms_source), wms_source
            )
            self._assert_no_error_emitted()

        with self.subTest("PostGIS"):
            postgis_source = "dbname='demo' host=sandbox.nextgis.com port=54321 user='demo' password='demo123' key='id' checkPrimaryKeyUnicity='1' table=\"public\".\"madcity\" (geom)"
            self.assertEqual(
                QgsPathResolver().readPath(postgis_source), postgis_source
            )
            self._assert_no_error_emitted()

        connection = self.connection(TestConnection.SandboxGuest)
        (self.cache_directory / connection.domain_uuid).mkdir(
            exist_ok=True, parents=True
        )

        with self.subTest("GeoTIFF"):
            raster_path = (
                self.cache_directory / connection.domain_uuid / "1.tiff"
            )
            raster_path.touch()
            raster_source = str(raster_path)
            self.assertEqual(
                QgsPathResolver().readPath(raster_source), raster_source
            )
            self._assert_no_error_emitted()

        with self.subTest("Simple GPKG"):
            options = QgsVectorFileWriter.SaveVectorOptions()
            options.driverName = "GPKG"
            options.layerName = "vector_layer"
            options.fileEncoding = "UTF-8"
            options.layerOptions = QgsVectorFileWriter.defaultDatasetOptions(
                "GPKG"
            )
            gpkg_path = str(
                self.cache_directory / connection.domain_uuid / "1.gpkg"
            )
            writer = QgsVectorFileWriter.create(
                fileName=gpkg_path,
                fields=QgsFields(),
                geometryType=WkbType.Point,
                transformContext=QgsProject.instance().transformContext(),
                srs=QgsCoordinateReferenceSystem.fromEpsgId(3857),
                options=options,
            )
            assert writer is not None
            writer = None

            gpkg_source = f"{gpkg_path}|layername=wrong_name"
            self.assertEqual(
                QgsPathResolver().readPath(gpkg_source), gpkg_source
            )
            self._assert_error_emitted()

    def test_wrong_path(self) -> None:
        connection = self.connection(TestConnection.SandboxGuest)

        with self.subTest("Without uuid"):
            source = str(self.cache_directory / "abc" / "1.gpkg")
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

        with self.subTest("Without id"):
            domain_uuid = connection.domain_uuid

            (self.cache_directory / domain_uuid).mkdir(
                parents=True, exist_ok=True
            )

            temp_file = self.cache_directory / domain_uuid / "abc.gpkg"
            temp_file.touch()

            source = str(temp_file)
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

    def test_relative_non_container_path(self) -> None:
        path = Path("some_file.gpkg")
        for i in range(3):
            with self.subTest(f"With {i + 1} parent directories"):
                self.assertEqual(
                    QgsPathResolver().readPath(str(path)), str(path)
                )
                self._assert_no_error_emitted()

            path = Path(str(i)) / path

    def test_without_connections(self) -> None:
        domain_uuid = str(uuid.uuid4())
        (self.cache_directory / domain_uuid).mkdir(parents=True, exist_ok=True)
        temp_file = self.cache_directory / domain_uuid / "1.gpkg"
        source = str(temp_file)

        with self.subTest("Not existed container"):
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()
            self.assertFalse(temp_file.exists())

        with self.subTest("Existed container"):
            temp_file.touch()
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

    @mock_container(TestData.Points)
    def test_retry_cached_geopackage_open(
        self, container_mock: MagicMock, qgs_layer: QgsVectorLayer
    ) -> None:
        self._move_container(container_mock)
        path = container_mock.path
        connection = self.connection(TestConnection.SandboxGuest)
        source = f"/old/{connection.domain_uuid}/{path.name}"
        connect = sqlite3.connect
        failed = False

        def open_database(database, **kwargs):
            nonlocal failed
            if path.name in str(database) and not failed:
                failed = True
                raise sqlite3.OperationalError("unable to open database file")
            return connect(database, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=open_database):
            restored = self._path_preprocessor(source)
        self.assertTrue(failed)
        self.assertEqual(restored, str(path))

    def test_missing_layer_probe_does_not_create_database(self) -> None:
        path = self.project_directory / "missing.gpkg"
        layer = QgsVectorLayer(str(path), "missing", "ogr")
        self.assertFalse(is_ngw_container(layer, check_metadata=True))
        self.assertFalse(path.exists())

    @mock_container(TestData.Points)
    def test_existed(
        self, container_mock: MagicMock, qgs_layer: QgsVectorLayer
    ) -> None:
        self._move_container(container_mock)

        table_name = container_mock.metadata.table_name
        layername = f"|layername={table_name}"

        with self.subTest("Absolute path"):
            self.assertTrue(container_mock.path.is_absolute())
            source = str(container_mock.path)
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

        with self.subTest("Relative path"):
            source = QDir(str(self.project_directory)).relativeFilePath(
                str(container_mock.path)
            )
            self.assertTrue(
                source.startswith("..") and source.endswith(".gpkg")
            )
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

        with self.subTest("Absolute path with layer name"):
            self.assertTrue(container_mock.path.is_absolute())
            source = f"{container_mock.path}{layername}"
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

        with self.subTest("Relative path with layer name"):
            source = (
                QDir(str(self.project_directory)).relativeFilePath(
                    str(container_mock.path)
                )
                + layername
            )
            self.assertTrue(
                source.startswith("..")
                and source.endswith(".gpkg" + layername)
            )
            self.assertEqual(QgsPathResolver().readPath(source), source)
            self._assert_no_error_emitted()

    @mock_container(TestData.Points)
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.NGWResourceFactory"
    )
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.QgsNgwConnection"
    )
    def test_outdated_cached_container_without_local_changes_is_recreated(
        self,
        container_mock: MagicMock,
        qgs_layer: QgsVectorLayer,
        connection_mock: MagicMock,
        factory_mock: MagicMock,
    ) -> None:
        resource = self.resource(TestData.Points)
        creation_mock = MagicMock()
        creation_mock.get_resource.return_value = resource
        factory_mock.return_value = creation_mock

        permissions_mock = MagicMock()
        permissions_mock.get.return_value = {
            "data": {"write": True, "read": True}
        }
        connection_mock.return_value = permissions_mock

        self._move_container(container_mock)
        set_container_version(container_mock.path, "0.1.0")
        self.assertEqual(
            container_metadata(container_mock.path).container_version, "0.1.0"
        )

        source = f"{container_mock.path}|layername=old_layer_name"
        restored_source = QgsPathResolver().readPath(source)

        metadata = container_metadata(container_mock.path)
        self.assertEqual(
            restored_source,
            f"{container_mock.path}|layername={metadata.table_name}",
        )
        self.assertEqual(
            metadata.container_version,
            NgConnectSettings().supported_container_version,
        )
        self.assertTrue(metadata.is_not_initialized)
        self.assertEqual(metadata.features_count, 0)
        self._assert_no_error_emitted()

    def test_old_schema_container_metadata_is_read_without_new_tables(
        self,
    ) -> None:
        container_path = self.create_temp_file(".gpkg")
        copy_legacy_36_points_container(container_path)

        metadata = container_metadata(container_path)
        changes = container_changes(container_path)

        self.assertFalse(metadata.is_schema_complete)
        self.assertFalse(metadata.has_changes)
        self.assertEqual(changes.added_features_count, 0)
        self.assertEqual(changes.removed_features_count, 0)
        self.assertEqual(changes.restored_features_count, 0)
        self.assertEqual(changes.updated_features_count, 0)

    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.NGWResourceFactory"
    )
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.QgsNgwConnection"
    )
    def test_old_schema_cached_container_without_local_changes_is_recreated(
        self,
        connection_mock: MagicMock,
        factory_mock: MagicMock,
    ) -> None:
        resource = self.resource(TestData.Points)
        connection = self.connection(TestConnection.SandboxGuest)
        creation_mock = MagicMock()
        creation_mock.get_resource.return_value = resource
        factory_mock.return_value = creation_mock

        permissions_mock = MagicMock()
        permissions_mock.get.return_value = {
            "data": {"write": True, "read": True}
        }
        connection_mock.return_value = permissions_mock

        container_path = self._storage_service().ensure_container_placeholder(
            connection.domain_uuid,
            resource.resource_id,
        )
        copy_legacy_36_points_container(container_path)
        set_container_connection_metadata(
            container_path,
            connection_id=connection.id,
            instance_id=connection.domain_uuid,
        )
        self.assertFalse(container_metadata(container_path).is_schema_complete)

        source = f"{container_path}|layername=old_layer_name"
        restored_source = QgsPathResolver().readPath(source)

        metadata = container_metadata(container_path)
        self.assertEqual(
            restored_source,
            f"{container_path}|layername={metadata.table_name}",
        )
        self.assertTrue(metadata.is_schema_complete)
        self.assertTrue(metadata.is_not_initialized)
        self.assertEqual(metadata.features_count, 0)
        self._assert_no_error_emitted()

    @mock_container(TestData.Points)
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.NGWResourceFactory"
    )
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.QgsNgwConnection"
    )
    def test_outdated_cached_container_with_local_changes_is_preserved(
        self,
        container_mock: MagicMock,
        qgs_layer: QgsVectorLayer,
        connection_mock: MagicMock,
        factory_mock: MagicMock,
    ) -> None:
        self._move_container(container_mock)
        set_container_version(container_mock.path, "0.1.0")
        mark_container_changed(container_mock.path)

        metadata_before = container_metadata(container_mock.path)
        self.assertTrue(metadata_before.has_changes)

        source = f"{container_mock.path}|layername=old_layer_name"
        restored_source = QgsPathResolver().readPath(source)

        metadata_after = container_metadata(container_mock.path)
        self.assertEqual(
            restored_source,
            f"{container_mock.path}|layername={metadata_after.table_name}",
        )
        self.assertEqual(metadata_after.container_version, "0.1.0")
        self.assertTrue(metadata_after.has_changes)
        factory_mock.assert_not_called()
        connection_mock.assert_not_called()
        self._assert_no_error_emitted()

    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.NGWResourceFactory"
    )
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.QgsNgwConnection"
    )
    def test_old_schema_cached_container_with_local_changes_is_preserved(
        self,
        connection_mock: MagicMock,
        factory_mock: MagicMock,
    ) -> None:
        resource = self.resource(TestData.Points)
        connection = self.connection(TestConnection.SandboxGuest)
        container_path = self._storage_service().ensure_container_placeholder(
            connection.domain_uuid,
            resource.resource_id,
        )
        copy_legacy_36_points_container(container_path)
        set_container_connection_metadata(
            container_path,
            connection_id=connection.id,
            instance_id=connection.domain_uuid,
        )
        mark_container_changed(container_path)

        metadata_before = container_metadata(container_path)
        self.assertFalse(metadata_before.is_schema_complete)
        self.assertTrue(metadata_before.has_changes)

        source = f"{container_path}|layername=old_layer_name"
        restored_source = QgsPathResolver().readPath(source)

        metadata_after = container_metadata(container_path)
        self.assertEqual(
            restored_source,
            f"{container_path}|layername={metadata_after.table_name}",
        )
        self.assertFalse(metadata_after.is_schema_complete)
        self.assertTrue(metadata_after.has_changes)
        factory_mock.assert_not_called()
        connection_mock.assert_not_called()
        self._assert_no_error_emitted()

    @mock_container(TestData.Points)
    def test_old_existed(
        self, container_mock: MagicMock, qgs_layer: QgsVectorLayer
    ) -> None:
        self._move_container(container_mock)
        old_layername = "|layername=old_layer_name"
        table_name = container_mock.metadata.table_name
        new_layername = f"|layername={table_name}"

        with self.subTest("Absolute path"):
            self.assertTrue(container_mock.path.is_absolute())
            old_source = f"{container_mock.path}{old_layername}"
            new_source = f"{container_mock.path}{new_layername}"
            self.assertEqual(
                QgsPathResolver().readPath(old_source), new_source
            )
            self._assert_no_error_emitted()

        with self.subTest("Relative path"):
            relative_path = QDir(str(self.project_directory)).relativeFilePath(
                str(container_mock.path)
            )
            self.assertTrue(
                relative_path.startswith("..")
                and relative_path.endswith(".gpkg")
            )

            old_source = relative_path + old_layername
            new_source = relative_path + new_layername

            self.assertEqual(
                QgsPathResolver().readPath(old_source), new_source
            )
            self._assert_no_error_emitted()

    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.NGWResourceFactory"
    )
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.QgsNgwConnection"
    )
    def test_indexed_path_from_another_profile_without_local_entry(
        self, connection_mock: MagicMock, factory_mock: MagicMock
    ) -> None:
        resource = self.resource(TestData.Points)
        connection = self.connection(TestConnection.SandboxGuest)
        factory_mock.return_value.get_resource.return_value = resource
        connection_mock.return_value.get.return_value = {
            "data": {"write": False, "read": True}
        }
        storage = self._storage_service()
        local_path = storage.container_path(
            connection.domain_uuid, resource.resource_id
        )
        source = "../../Users/user/NGConnect/" + "/".join(
            local_path.parts[-3:]
        )
        self.assertIsNone(storage.layer_key_for_path(Path(source)))
        unrelated = source.replace(local_path.name, "999999.gpkg")
        self.assertEqual(self._path_preprocessor(unrelated), unrelated)
        connection_mock.return_value.get.assert_not_called()
        resolver = QgsPathResolver(QgsProject.instance().fileName())
        resolved = resolver.readPath(source)
        self.assertEqual(Path(resolved), local_path)
        self.assertTrue(local_path.is_file())
        self.assertIsNotNone(storage.layer_key_for_path(local_path))

    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.NGWResourceFactory"
    )
    @patch(
        "nextgis_connect.legacy.detached_editing.container.path_preprocessor.QgsNgwConnection"
    )
    def test_not_existed(
        self, connection_mock: MagicMock, factory_mock: MagicMock
    ) -> None:
        resource = self.resource(TestData.Points)
        connection = self.connection(TestConnection.SandboxGuest)
        layer_name = f"|layername=vector_layer_{resource.resource_id}"

        creation_mock = MagicMock()
        creation_mock.get_resource.side_effect = lambda *_args, **_kwargs: (
            self.resource(TestData.Points)
        )
        factory_mock.return_value = creation_mock

        permissions_mock = MagicMock()
        permissions_mock.get.return_value = {
            "data": {"write": True, "read": True}
        }
        connection_mock.return_value = permissions_mock

        container_path = self._storage_service().ensure_container_placeholder(
            connection.domain_uuid, resource.resource_id
        )

        self.assertTrue(container_path.is_absolute())

        with self.subTest("Absolute path"):
            source = str(container_path)
            restored_source = QgsPathResolver().readPath(source)
            self.assertEqual(restored_source, source)
            self._assert_no_error_emitted()

            layer = QgsVectorLayer(restored_source, "test layer", "ogr")
            self.assertTrue(layer.isValid())
            del layer
            container_path.unlink()
            self.assertFalse(container_path.exists())

        with self.subTest("Relative path"):
            source = QDir(str(self.project_directory)).relativeFilePath(
                str(container_path)
            )
            self.assertTrue(
                source.startswith("..") and source.endswith(".gpkg")
            )
            restored_source = QgsPathResolver().readPath(source)
            self.assertEqual(restored_source, source)
            self._assert_no_error_emitted()

            layer = QgsVectorLayer(str(container_path), "test layer", "ogr")
            self.assertTrue(layer.isValid())
            del layer
            container_path.unlink()
            self.assertFalse(container_path.exists())

        with self.subTest("Absolute path with layer name"):
            source = f"{container_path}{layer_name}"
            restored_source = QgsPathResolver().readPath(source)
            self.assertEqual(restored_source, source)
            self._assert_no_error_emitted()

            layer = QgsVectorLayer(restored_source, "test layer", "ogr")
            self.assertTrue(layer.isValid())
            del layer
            container_path.unlink()
            self.assertFalse(container_path.exists())

        with self.subTest("Relative path with layer name"):
            source = QDir(str(self.project_directory)).relativeFilePath(
                str(container_path)
            )
            self.assertTrue(
                source.startswith("..") and source.endswith(".gpkg")
            )

            source += layer_name
            restored_source = QgsPathResolver().readPath(source)
            self.assertEqual(restored_source, source)
            self._assert_no_error_emitted()

            layer = QgsVectorLayer(str(container_path), "test layer", "ogr")
            self.assertTrue(layer.isValid())
            del layer
            container_path.unlink()
            self.assertFalse(container_path.exists())

    @mock_container(TestData.Points)
    def test_from_windows_to_current(
        self, container_mock: MagicMock, qgs_layer: QgsVectorLayer
    ) -> None:
        self._move_container(container_mock)
        connection = self.connection(TestConnection.SandboxGuest)
        resource = self.resource(TestData.Points)
        layer_name = container_mock.metadata.table_name

        current_layer_path = (
            self._storage_service().ensure_container_placeholder(
                connection.domain_uuid, resource.resource_id
            )
        )

        with self.subTest("Absolute path"):
            windows_source = (
                r"C:/Users/User/AppData/Local/NextGIS/ngqgis/cache/NGConnect/"
                + connection.domain_uuid
                + "/"
                + f"{resource.resource_id}.gpkg|layername={layer_name}"
            )

            current_source = str(
                f"{current_layer_path}|layername={layer_name}"
            )
            self.assertEqual(
                QgsPathResolver().readPath(windows_source), current_source
            )
            self._assert_no_error_emitted()

        with self.subTest("Absolute path with backslashes"):
            windows_source = (
                r"C:\Users\User\AppData\Local\NextGIS\ngqgis\cache\NGConnect"
                "\\"
                + connection.domain_uuid
                + "\\"
                + f"{resource.resource_id}.gpkg|layername={layer_name}"
            )

            current_source = str(
                f"{current_layer_path}|layername={layer_name}"
            )
            self.assertEqual(
                QgsPathResolver().readPath(windows_source), current_source
            )
            self._assert_no_error_emitted()

        with self.subTest("Relative path"):
            posix_source = (
                r"../../AppData/Local/NextGIS/ngqgis/cache/NGConnect/"
                + connection.domain_uuid
                + "/"
                + f"{resource.resource_id}.gpkg|layername={layer_name}"
            )

            current_source = (
                QDir(str(self.project_directory)).relativeFilePath(
                    str(container_mock.path)
                )
                + f"|layername={layer_name}"
            )

            self.assertEqual(
                QgsPathResolver().readPath(posix_source), current_source
            )
            self._assert_no_error_emitted()

        with self.subTest("Relative path with backslashes"):
            posix_source = (
                r"..\..\AppData\Local\NextGIS\ngqgis\cache\NGConnect"
                "\\"
                + connection.domain_uuid
                + "/"
                + f"{resource.resource_id}.gpkg|layername={layer_name}"
            )

            current_source = (
                QDir(str(self.project_directory)).relativeFilePath(
                    str(container_mock.path)
                )
                + f"|layername={layer_name}"
            )

            self.assertEqual(
                QgsPathResolver().readPath(posix_source), current_source
            )
            self._assert_no_error_emitted()

    @mock_container(TestData.Points)
    def test_from_unix_to_current(
        self, container_mock: MagicMock, qgs_layer: QgsVectorLayer
    ) -> None:
        self._move_container(container_mock)
        connection = self.connection(TestConnection.SandboxGuest)
        resource = self.resource(TestData.Points)
        layer_name = container_mock.metadata.table_name

        with self.subTest("Absolute path"):
            posix_source = (
                "/home/user/.cache/NextGIS/ngqgis/NGConnect/"
                + connection.domain_uuid
                + "/"
                + f"{resource.resource_id}.gpkg|layername={layer_name}"
            )

            current_layer_path = (
                self._storage_service().ensure_container_placeholder(
                    connection.domain_uuid,
                    resource.resource_id,
                )
            )
            current_source = str(
                f"{current_layer_path}|layername={layer_name}"
            )

            self.assertEqual(
                QgsPathResolver().readPath(posix_source), current_source
            )
            self._assert_no_error_emitted()

    def _move_container(self, container_mock: MagicMock) -> None:
        resource = self.resource(TestData.Points)
        connection = self.connection(TestConnection.SandboxGuest)

        container_path = self._storage_service().ensure_container_placeholder(
            connection.domain_uuid, resource.resource_id
        )
        container_path.parent.mkdir(exist_ok=True, parents=True)

        cp(container_mock.path, container_path)

        container_mock.path = container_path

    def _storage_service(self) -> DetachedStorageService:
        return DetachedStorageService(self.cache_directory)


if __name__ == "__main__":
    unittest.main()
