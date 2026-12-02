# NextGIS Connect
# Copyright (C) 2026  NextGIS
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qgis.core import QgsFeedback, QgsPointCloudLayer
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

from nextgis_connect.legacy.ngw.qgis import (
    point_cloud_upload_preparer as preparation,
)
from nextgis_connect.legacy.ngw.qgis.point_cloud_upload_preparer import (
    CopcConversion,
    PointCloudUploadPreparer,
)
from nextgis_connect.platform.qgis.errors import (
    DataPreparationError,
    NgConnectError,
)


def _point_cloud(source: str, provider: str = "copc") -> Mock:
    layer = Mock(spec=QgsPointCloudLayer)
    layer.source.return_value = source
    layer.providerType.return_value = provider
    layer.isValid.return_value = True
    layer.customProperty.return_value = None
    return layer


def test_local_copc_reuses_current_file_even_with_saved_ngw_properties(
    qgis_app, tmp_path, monkeypatch
) -> None:
    source = tmp_path / "current.copc.laz"
    source.write_bytes(b"source")
    layer = _point_cloud(str(source))
    layer.customProperty.side_effect = {
        preparation.NGW_CONNECTION_ID_PROPERTY: "old-connection",
        preparation.NGW_INSTANCE_ID_PROPERTY: "old-instance",
        preparation.NGW_RESOURCE_ID_PROPERTY: 42,
    }.get
    connections = Mock()
    monkeypatch.setattr(preparation, "NgwConnectionsManager", connections)
    conversion = Mock()

    prepared = PointCloudUploadPreparer(conversion=conversion).prepare(layer)
    prepared.cleanup()

    assert prepared.upload_path == source
    assert source.read_bytes() == b"source"
    conversion.run.assert_not_called()
    connections.assert_not_called()


@pytest.mark.parametrize("suffix", [".las", ".laz"])
def test_local_las_and_laz_are_converted_and_cleanup_preserves_source(
    qgis_app, tmp_path, monkeypatch, suffix
) -> None:
    source = tmp_path / f"source{suffix}"
    source.write_bytes(b"source")
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    output = work_dir / "source.copc.laz"
    output.write_bytes(b"converted")
    monkeypatch.setattr(
        PointCloudUploadPreparer, "_temporary_directory", lambda self: work_dir
    )
    conversion = Mock()
    conversion.run.return_value = ({"OUTPUT_LAYERS": [str(output)]}, None)
    feedback = QgsFeedback()

    prepared = PointCloudUploadPreparer(
        conversion=conversion, feedback=feedback
    ).prepare(_point_cloud(str(source), "pdal"))

    assert prepared.upload_path == output
    conversion.run.assert_called_once_with(source, work_dir, feedback, None)
    prepared.cleanup()
    assert not work_dir.exists()
    assert source.is_file()


@pytest.mark.parametrize(
    ("source_path", "uri_auth", "download_auth"),
    [
        ("/api/resource/42/point_cloud.copc.laz", "", "linked-auth"),
        ("/api/resource/99/point_cloud.copc.laz", "", ""),
        ("/api/resource/42/point_cloud.copc.laz", "uri-auth", "uri-auth"),
    ],
)
def test_remote_copc_downloads_current_url_with_matching_authentication(
    qgis_app, tmp_path, monkeypatch, source_path, uri_auth, download_auth
) -> None:
    url = f"https://example.test{source_path}"
    encoded_uri = f"{url} authcfg='{uri_auth}'" if uri_auth else url
    layer = _point_cloud(encoded_uri)
    layer.customProperty.side_effect = {
        preparation.NGW_CONNECTION_ID_PROPERTY: "connection-1",
        preparation.NGW_INSTANCE_ID_PROPERTY: "instance-1",
        preparation.NGW_RESOURCE_ID_PROPERTY: 42,
    }.get
    metadata = Mock()
    metadata.decodeUri.return_value = {"path": url, "authcfg": uri_auth}
    registry = Mock()
    registry.providerMetadata.return_value = metadata
    monkeypatch.setattr(
        preparation,
        "QgsProviderRegistry",
        SimpleNamespace(instance=lambda: registry),
    )
    manager = Mock()
    manager.connection.return_value = SimpleNamespace(
        url="https://example.test",
        domain_uuid="instance-1",
        auth_config_id="linked-auth",
    )
    monkeypatch.setattr(preparation, "NgwConnectionsManager", lambda: manager)
    work_dir = tmp_path / "download"
    work_dir.mkdir()
    monkeypatch.setattr(
        PointCloudUploadPreparer, "_temporary_directory", lambda self: work_dir
    )
    conversion = Mock()
    preparer = PointCloudUploadPreparer(conversion=conversion)

    def download(source_url, auth_config_id, output_path):
        assert source_url.toString() == url
        assert auth_config_id == download_auth
        output_path.write_bytes(b"downloaded COPC")

    downloader = Mock(side_effect=download)
    monkeypatch.setattr(preparer, "_download", downloader)

    prepared = preparer.prepare(layer)

    metadata.decodeUri.assert_called_once_with(encoded_uri)
    downloader.assert_called_once()
    assert prepared.upload_path.read_bytes() == b"downloaded COPC"
    conversion.run.assert_not_called()
    prepared.cleanup()
    assert not work_dir.exists()


def test_copc_start_failure_reports_diagnostic_and_cleans_work_directory(
    qgis_app, tmp_path, monkeypatch
) -> None:
    source = tmp_path / "source.las"
    source.touch()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(
        PointCloudUploadPreparer, "_temporary_directory", lambda self: work_dir
    )
    conversion = CopcConversion()
    monkeypatch.setattr(
        conversion,
        "_create_task",
        Mock(side_effect=RuntimeError("Cannot start PDAL")),
    )

    with pytest.raises(DataPreparationError) as error:
        PointCloudUploadPreparer(conversion=conversion).prepare(
            _point_cloud(str(source), "pdal")
        )

    assert "Cannot start PDAL" in error.value.detail
    assert not work_dir.exists()
    assert source.is_file()


def test_copc_cancellation_waits_for_processing_before_cleaning_up(
    qgis_app, tmp_path, monkeypatch
) -> None:
    source = tmp_path / "source.las"
    source.touch()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(
        PointCloudUploadPreparer, "_temporary_directory", lambda self: work_dir
    )
    feedback = QgsFeedback()
    events = []

    class ProcessingTask(QObject):
        executed = pyqtSignal(bool, dict)

        def __init__(
            self, _algorithm, parameters, _context, processing_feedback
        ):
            super().__init__()
            assert parameters["LAYERS"] == [str(source)]
            assert Path(parameters["OUTPUT"]) == work_dir
            self.processing_feedback = processing_feedback

        def cancel(self):
            events.append(("cancel requested", work_dir.exists()))
            self.processing_feedback.cancel()
            QTimer.singleShot(0, self.complete)

        def complete(self):
            events.append(("processing finished", work_dir.exists()))
            self.executed.emit(False, {})

    task_manager = Mock()
    watchdog = QTimer()
    watchdog.setSingleShot(True)

    def add_task(task):
        # Release the nested event loop even if cancellation never reaches the task.
        watchdog.timeout.connect(task.complete)
        watchdog.start(1000)
        QTimer.singleShot(0, feedback.cancel)
        return 1

    task_manager.addTask.side_effect = add_task
    registry = Mock()
    monkeypatch.setattr(
        preparation,
        "QgsApplication",
        SimpleNamespace(
            taskManager=lambda: task_manager,
            processingRegistry=lambda: registry,
        ),
    )
    monkeypatch.setattr(
        preparation, "QgsProcessingAlgRunnerTask", ProcessingTask
    )
    preparer = PointCloudUploadPreparer(
        feedback=feedback, conversion=CopcConversion()
    )

    try:
        with pytest.raises(NgConnectError, match="Request was canceled"):
            preparer.prepare(_point_cloud(str(source), "pdal"))
    finally:
        watchdog.stop()

    assert events == [
        ("cancel requested", True),
        ("processing finished", True),
    ]
    assert not work_dir.exists()
    assert source.is_file()
