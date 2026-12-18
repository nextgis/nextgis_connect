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

import os
from pathlib import Path
from typing import Iterator, List, Optional, Tuple
from unittest import mock

import pytest
from osgeo import gdal, osr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsLayerTree,
    QgsLayerTreeGroup,
    QgsRasterLayer,
    QgsVectorLayer,
)
from qgis.PyQt import uic
from qgis.PyQt.QtWidgets import QComboBox, QMessageBox

import nextgis_connect.legacy.shell.presentation.dock.upload_crs_confirmation as confirmation_module
from nextgis_connect.legacy.ngw.core.ngw_srs import (
    WEB_MERCATOR_SRS_ID,
    clear_srs_cache,
    find_srs_id,
    layers_without_srs,
    upload_crs,
    web_gis_epsg_codes,
)
from nextgis_connect.legacy.ngw.core.ngw_vector_layer import NGWVectorLayer
from nextgis_connect.legacy.ngw.qgis.ngw_resource_model_4qgis import (
    NGWUpdateVectorLayer,
    QGISResourceJob,
)
from nextgis_connect.legacy.settings.ng_connect_settings import (
    NgConnectSettings,
)
from nextgis_connect.legacy.shell.presentation.dock.upload_crs_confirmation import (
    confirm_upload_crs,
    layers_of_nodes,
)
from tests.srs_test_data import (
    CUSTOM_SRS_ID,
    catalog_requests,
    web_gis_connection,
)

SQUARE_WKT = (
    "POLYGON((441000 4523000, 442000 4523000, 442000 4524000, "
    "441000 4524000, 441000 4523000))"
)
UPLOAD_BUTTON = "Upload in EPSG:3857"
LOCAL_PROJ = (
    "+proj=tmerc +lat_0=40.8 +lon_0=14.25 +k=1 +x_0=1000 +y_0=1000 "
    "+ellps=GRS80 +units=m +no_defs"
)
CANCEL_BUTTON = "Cancel upload"
SETTINGS_UI = (
    Path(__file__).parents[2]
    / "src/nextgis_connect/legacy/settings/ui/settings_dialog_base.ui"
)


@pytest.fixture(autouse=True)
def clean_srs_cache() -> Iterator[None]:
    clear_srs_cache()
    yield
    clear_srs_cache()


@pytest.fixture
def source_crs_mode(reset_qgis_settings: None) -> None:
    del reset_qgis_settings
    NgConnectSettings().upload_in_source_crs = True


# Settings


def test_setting_defaults_to_web_mercator(reset_qgis_settings: None) -> None:
    del reset_qgis_settings
    assert NgConnectSettings().upload_in_source_crs is False


def test_setting_is_saved(reset_qgis_settings: None) -> None:
    del reset_qgis_settings
    NgConnectSettings().upload_in_source_crs = True
    assert NgConnectSettings().upload_in_source_crs is True


def test_settings_form_has_crs_choice(qgis_app) -> None:
    del qgis_app
    widget = uic.loadUi(str(SETTINGS_UI))
    assert isinstance(widget.uploadCrsComboBox, QComboBox)


# Web GIS systems


def test_only_systems_with_epsg_id_are_used(qgis_app) -> None:
    del qgis_app
    codes = web_gis_epsg_codes(web_gis_connection())
    assert codes == frozenset({4326, 3857, 7792})


@pytest.mark.parametrize(
    ("authid", "expected"),
    [
        ("EPSG:7792", 7792),
        ("EPSG:4326", 4326),
        ("EPSG:3857", 3857),
        # Only a custom system (990001) has this definition
        ("EPSG:7791", None),
        ("EPSG:3003", None),
    ],
)
def test_find_srs_id(qgis_app, authid: str, expected: Optional[int]) -> None:
    del qgis_app
    crs = QgsCoordinateReferenceSystem(authid)
    assert find_srs_id(web_gis_connection(), crs) == expected


def test_find_srs_id_never_returns_custom_system(qgis_app) -> None:
    del qgis_app
    connection = web_gis_connection()
    crs = QgsCoordinateReferenceSystem("EPSG:7791")
    assert find_srs_id(connection, crs) != CUSTOM_SRS_ID


def test_web_mercator_does_not_read_systems(qgis_app) -> None:
    del qgis_app
    connection = web_gis_connection()
    crs = QgsCoordinateReferenceSystem("EPSG:3857")
    assert find_srs_id(connection, crs) == WEB_MERCATOR_SRS_ID
    assert catalog_requests(connection) == 0


def test_crs_without_epsg_code_has_no_system(qgis_app) -> None:
    del qgis_app
    assert find_srs_id(web_gis_connection(), None) is None
    invalid = QgsCoordinateReferenceSystem()
    assert find_srs_id(web_gis_connection(), invalid) is None


def test_systems_are_read_once_unless_refreshed(qgis_app) -> None:
    del qgis_app
    connection = web_gis_connection()
    web_gis_epsg_codes(connection)
    web_gis_epsg_codes(connection)
    assert catalog_requests(connection) == 1

    web_gis_epsg_codes(connection, refresh=True)
    assert catalog_requests(connection) == 2


def test_failed_systems_request_is_retried(qgis_app) -> None:
    del qgis_app
    connection = web_gis_connection()
    connection.get.side_effect = RuntimeError("offline")
    assert web_gis_epsg_codes(connection) == frozenset({3857})

    connection.get.side_effect = None
    connection.get.return_value = [
        {"id": 7792, "auth_name": "EPSG", "auth_srid": 7792}
    ]
    assert web_gis_epsg_codes(connection) == frozenset({7792})


# Layers


def test_upload_crs_of_vector_layer(qgis_app) -> None:
    del qgis_app
    crs = upload_crs(_polygon_layer("EPSG:7792"))
    assert crs is not None
    assert crs.authid() == "EPSG:7792"


def test_upload_crs_of_raster_layer(qgis_app, tmp_path: Path) -> None:
    del qgis_app
    crs = upload_crs(_raster_layer(tmp_path, 7792))
    assert crs is not None
    assert crs.authid() == "EPSG:7792"


def test_layers_without_crs_are_ignored(qgis_app) -> None:
    del qgis_app
    table = QgsVectorLayer("None?field=name:string", "Table", "memory")
    wms = QgsRasterLayer(
        "type=xyz&url=https://tile.example.test/{z}/{x}/{y}.png",
        "Basemap",
        "wms",
    )
    assert upload_crs(table) is None
    assert upload_crs(wms) is None
    assert upload_crs(None) is None


def test_layers_without_srs(qgis_app) -> None:
    del qgis_app
    connection = web_gis_connection()
    kept = _polygon_layer("EPSG:7792", "Kept")
    missing = _polygon_layer("EPSG:3003", "Missing")
    mercator = _polygon_layer("EPSG:3857", "Mercator")

    result = layers_without_srs(
        connection, [kept, missing, missing, mercator, None]
    )

    assert result == [missing]


def test_layers_without_srs_reads_systems_again(qgis_app) -> None:
    del qgis_app
    connection = web_gis_connection()
    layers = [_polygon_layer("EPSG:7792")]
    layers_without_srs(connection, layers)
    layers_without_srs(connection, layers)
    assert catalog_requests(connection) == 2


def test_layers_of_nodes_includes_groups(qgis_app) -> None:
    del qgis_app
    single = _polygon_layer("EPSG:7792", "Single")
    nested = _polygon_layer("EPSG:3003", "Nested")
    group = QgsLayerTreeGroup("Group")
    group.addLayer(nested)
    tree = QgsLayerTree()
    layer_node = tree.addLayer(single)

    layers = layers_of_nodes([layer_node, group])

    assert layers == [single, nested]


# Upload job


def test_default_mode_uploads_in_web_mercator(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings
    connection = web_gis_connection()
    job = QGISResourceJob()

    srs_id, crs = job._upload_srs(
        QgsCoordinateReferenceSystem("EPSG:7792"), connection, "Sites"
    )

    assert srs_id == WEB_MERCATOR_SRS_ID
    assert crs.authid() == "EPSG:3857"
    assert catalog_requests(connection) == 0


def test_source_crs_mode_keeps_crs_known_to_web_gis(
    source_crs_mode: None,
) -> None:
    del source_crs_mode
    job = QGISResourceJob()

    srs_id, crs = job._upload_srs(
        QgsCoordinateReferenceSystem("EPSG:7792"),
        web_gis_connection(),
        "Sites",
    )

    assert srs_id == 7792
    assert crs.authid() == "EPSG:7792"


def test_source_crs_mode_uses_web_mercator_for_unknown_crs(
    source_crs_mode: None,
) -> None:
    del source_crs_mode
    job = QGISResourceJob()

    srs_id, crs = job._upload_srs(
        QgsCoordinateReferenceSystem("EPSG:3003"),
        web_gis_connection(),
        "Old map",
    )

    assert srs_id == WEB_MERCATOR_SRS_ID
    assert crs.authid() == "EPSG:3857"


def test_prepared_gpkg_keeps_destination_crs(qgis_app) -> None:
    del qgis_app
    layer = _polygon_layer("EPSG:7792")
    job = QGISResourceJob()

    path, _ = job.prepareAsGPKG(
        layer, QgsCoordinateReferenceSystem("EPSG:7792")
    )
    try:
        prepared, extent = _read_gpkg(path)
        assert prepared.crs().authid() == "EPSG:7792"
        assert extent == (441000.0, 4523000.0, 442000.0, 4524000.0)
    finally:
        os.remove(path)


def test_prepared_gpkg_defaults_to_web_mercator(qgis_app) -> None:
    del qgis_app
    layer = _polygon_layer("EPSG:7792")
    job = QGISResourceJob()

    path, _ = job.prepareAsGPKG(layer)
    try:
        prepared, extent = _read_gpkg(path)
        assert prepared.crs().authid() == "EPSG:3857"
        # Easting near Naples in Pseudo-Mercator, not in UTM
        assert 1_590_000 < extent[0] < 1_595_000
    finally:
        os.remove(path)


def test_overwrite_in_default_mode_uses_web_mercator(
    reset_qgis_settings: None,
) -> None:
    del reset_qgis_settings
    prepare, connection = _overwrite("EPSG:7792", remote_srs_id=7792)

    assert prepare.call_args.args[1].authid() == "EPSG:3857"
    params = connection.put.call_args_list[0].kwargs["params"]
    assert params["vector_layer"]["srs"] == {"id": WEB_MERCATOR_SRS_ID}


def test_overwrite_in_source_crs_mode_keeps_layer_crs(
    source_crs_mode: None,
) -> None:
    del source_crs_mode
    prepare, connection = _overwrite("EPSG:7792", remote_srs_id=3857)

    assert prepare.call_args.args[1].authid() == "EPSG:7792"
    params = connection.put.call_args_list[0].kwargs["params"]
    assert params["vector_layer"]["srs"] == {"id": 7792}


# Confirmation


def test_no_question_in_default_mode(reset_qgis_settings: None) -> None:
    del reset_qgis_settings
    connection = web_gis_connection()
    box, texts = _message_box(clicking=CANCEL_BUTTON)

    with mock.patch.object(confirmation_module, "QMessageBox", box):
        result = confirm_upload_crs(
            None, connection, [_polygon_layer("EPSG:3003")]
        )

    assert result is True
    assert texts == []
    assert catalog_requests(connection) == 0


def test_no_question_when_web_gis_has_every_crs(
    source_crs_mode: None,
) -> None:
    del source_crs_mode
    box, texts = _message_box(clicking=CANCEL_BUTTON)

    with mock.patch.object(confirmation_module, "QMessageBox", box):
        result = confirm_upload_crs(
            None, web_gis_connection(), [_polygon_layer("EPSG:7792")]
        )

    assert result is True
    assert texts == []


def test_user_uploads_missing_crs_in_web_mercator(
    source_crs_mode: None,
) -> None:
    del source_crs_mode
    box, texts = _message_box(clicking=UPLOAD_BUTTON)
    layers = [
        _polygon_layer("EPSG:7792", "Sites"),
        _polygon_layer("EPSG:3003", "Old <map>"),
    ]

    with mock.patch.object(confirmation_module, "QMessageBox", box):
        result = confirm_upload_crs(None, web_gis_connection(), layers)

    assert result is True
    assert len(texts) == 1
    assert (
        "Old &lt;map&gt; (EPSG:3003 - Monte Mario / Italy zone 1)" in texts[0]
    )
    assert "Sites" not in texts[0]


def test_crs_without_epsg_code_is_named(source_crs_mode: None) -> None:
    del source_crs_mode
    box, texts = _message_box(clicking=CANCEL_BUTTON)
    layer = _polygon_layer(f"PROJ:{LOCAL_PROJ}", "Local")
    assert layer.sourceCrs().isValid()
    assert layer.sourceCrs().authid() == ""

    with mock.patch.object(confirmation_module, "QMessageBox", box):
        confirm_upload_crs(None, web_gis_connection(), [layer])

    assert "Local (no EPSG code)" in texts[0]


def test_user_cancels_upload(source_crs_mode: None) -> None:
    del source_crs_mode
    box, texts = _message_box(clicking=CANCEL_BUTTON)

    with mock.patch.object(confirmation_module, "QMessageBox", box):
        result = confirm_upload_crs(
            None, web_gis_connection(), [_polygon_layer("EPSG:3003")]
        )

    assert result is False
    assert len(texts) == 1


# Helpers


def _message_box(clicking: str) -> Tuple[type, List[str]]:
    """Return a message box class that clicks a button instead of
    waiting for the user."""
    texts: List[str] = []

    class MessageBox(QMessageBox):
        def exec(self) -> int:
            texts.append(self.text())
            for button in self.buttons():
                if button.text() == clicking:
                    button.click()
            return 0

    return MessageBox, texts


def _polygon_layer(authid: str, name: str = "Sites") -> QgsVectorLayer:
    layer = QgsVectorLayer(f"Polygon?crs={authid}", name, "memory")
    feature = QgsFeature(layer.fields())
    feature.setGeometry(QgsGeometry.fromWkt(SQUARE_WKT))
    layer.dataProvider().addFeatures([feature])
    return layer


def _raster_layer(directory: Path, epsg: int) -> QgsRasterLayer:
    path = str(directory / "raster.tif")
    dataset = gdal.GetDriverByName("GTiff").Create(path, 2, 2, 1)
    dataset.SetGeoTransform((441000, 10, 0, 4524000, 0, -10))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(epsg)
    dataset.SetProjection(srs.ExportToWkt())
    dataset = None

    layer = QgsRasterLayer(path, "Raster", "gdal")
    assert layer.isValid()
    return layer


def _read_gpkg(
    path: str,
) -> Tuple[QgsVectorLayer, Tuple[float, float, float, float]]:
    layer = QgsVectorLayer(path, "prepared", "ogr")
    assert layer.isValid()
    feature = next(layer.getFeatures())
    box = feature.geometry().boundingBox()
    extent = tuple(
        round(value, 3)
        for value in (
            box.xMinimum(),
            box.yMinimum(),
            box.xMaximum(),
            box.yMaximum(),
        )
    )
    return layer, extent


def _overwrite(
    local_authid: str, remote_srs_id: int
) -> Tuple[mock.Mock, mock.Mock]:
    """Overwrite a remote vector layer and return the calls made."""
    ngw_layer, connection = _vector_layer(remote_srs_id)
    qgis_layer = mock.Mock()
    qgis_layer.name.return_value = "Local layer"
    qgis_layer.fields.return_value = []
    qgis_layer.sourceCrs.return_value = QgsCoordinateReferenceSystem(
        local_authid
    )
    job = NGWUpdateVectorLayer(ngw_layer, qgis_layer)

    with mock.patch.object(
        job, "_ensure_no_geometry_supported"
    ), mock.patch.object(
        job, "isSuitableLayer", return_value=job.SUITABLE_LAYER
    ), mock.patch.object(
        job,
        "prepareImportVectorFile",
        return_value=("/tmp/fake.gpkg", None, None),
    ) as prepare, mock.patch(
        "nextgis_connect.legacy.ngw.qgis.ngw_resource_model_4qgis.os.remove"
    ):
        job._do()

    return prepare, connection


def _vector_layer(srs_id: int) -> Tuple[NGWVectorLayer, mock.Mock]:
    connection = web_gis_connection()

    factory = mock.Mock()
    factory.connection = connection

    ngw_layer = NGWVectorLayer(
        factory,
        {
            "resource": {
                "id": 7,
                "cls": "vector_layer",
                "parent": None,
                "owner_user": None,
                "display_name": "Remote layer",
                "description": "",
                "children": False,
                "interfaces": [],
            },
            "feature_layer": {
                "fields": [],
                "versioning": {"enabled": False},
            },
            "vector_layer": {
                "srs": {"id": srs_id},
                "geometry_type": "POLYGON",
            },
        },
    )
    factory.get_resource.return_value = ngw_layer

    return ngw_layer, connection
