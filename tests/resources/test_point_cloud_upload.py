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
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program. If not, see <https://www.gnu.org/licenses/>.

from pathlib import Path
from unittest.mock import Mock, call

import pytest
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeedback,
    QgsLayerTreeGroup,
    QgsPointCloudLayer,
    QgsProject,
)

from nextgis_connect.legacy.ngw.core.ngw_point_cloud_layer import (
    NGWPointCloudLayer,
)
from nextgis_connect.legacy.ngw.core.ngw_resource_creator import (
    ResourceCreator,
)
from nextgis_connect.legacy.ngw.core.ngw_resource_factory import (
    NGWResourceFactory,
)
from nextgis_connect.legacy.ngw.qgis.ngw_resource_model_4qgis import (
    QGISProjectUploader,
    QGISResourcesUploader,
)
from nextgis_connect.legacy.ngw.qgis.qgis_ngw_connection import (
    NgwServerFeature,
)
from nextgis_connect.platform.qgis.errors import (
    DataPreparationError,
    NgConnectError,
)

INSPECT_URL = "/api/component/point_cloud/inspect"
SRS_URL = "/api/component/spatial_ref_sys/"


def _parent_group(connection: Mock) -> Mock:
    parent = Mock()
    parent.res_factory = NGWResourceFactory(connection)
    parent.resource_id = 42
    parent.get_children.return_value = []
    parent.get_api_collection_url.return_value = "/api/resource/"
    return parent


@pytest.mark.parametrize("with_embedded_crs", [True, False])
def test_point_cloud_creation_uploads_inspects_and_uses_ngw_srs(
    qgis_app, with_embedded_crs
) -> None:
    connection = Mock()
    connection.tus_upload_file.return_value = {"id": "upload"}
    layer_crs = QgsCoordinateReferenceSystem.fromEpsgId(4326)
    registered_srs = {"id": 789, "wkt": layer_crs.toWkt()}
    inspection = {
        "crs": {"auth": "EPSG:3857"} if with_embedded_crs else None,
        "srs_candidates": [{"id": 789}] if with_embedded_crs else [],
    }
    connection.post.side_effect = [inspection, {"id": 99}]
    resource_json = {
        "resource": {
            "id": 99,
            "cls": "point_cloud_layer",
            "display_name": "Cloud",
            "parent": {"id": 42},
            "owner_user": {"id": 1},
        },
        "point_cloud_layer": {"srs": {"id": 789}},
    }
    connection.get.side_effect = (
        [resource_json]
        if with_embedded_crs
        else [[registered_srs], resource_json]
    )
    parent = _parent_group(connection)
    feedback = QgsFeedback()
    upload_callback, create_callback = Mock(), Mock()
    metadata = {"created_by": "NextGIS-Connect"}

    resource = ResourceCreator.create_point_cloud_layer(
        parent,
        "source.copc.laz",
        "Cloud",
        layer_crs,
        upload_callback,
        create_callback,
        metadata=metadata,
        feedback=feedback,
    )

    assert isinstance(resource, NGWPointCloudLayer)
    assert resource.resource_id == 99
    assert parent.common.children is True
    create_callback.assert_called_once_with()
    expected_calls = [
        call.tus_upload_file(
            "source.copc.laz", upload_callback, feedback=feedback
        ),
        call.post(INSPECT_URL, params={"id": "upload"}, feedback=feedback),
    ]
    if not with_embedded_crs:
        expected_calls.append(call.get(SRS_URL, feedback=feedback))
    expected_calls.extend(
        (
            call.post(
                "/api/resource/",
                params={
                    "resource": {
                        "cls": "point_cloud_layer",
                        "parent": {"id": 42},
                        "display_name": "Cloud",
                    },
                    "point_cloud_layer": {
                        "source": {"id": "upload"},
                        "srs": {"id": 789},
                    },
                    "resmeta": {"items": metadata},
                },
                is_lunkwill=True,
                feedback=feedback,
            ),
            call.get("/api/resource/99", feedback=feedback),
        )
    )
    assert connection.mock_calls == expected_calls


@pytest.mark.parametrize(
    "candidates",
    [
        [],
        [
            {"id": 123, "display_name": "First"},
            {"id": 456, "display_name": "Second"},
        ],
    ],
    ids=["unregistered", "ambiguous"],
)
def test_point_cloud_creation_discards_upload_without_unique_srs(
    qgis_app, candidates
) -> None:
    connection = Mock()
    connection.tus_upload_file.return_value = {"id": "upload"}
    connection.post.return_value = {
        "crs": {"auth": "EPSG:4326"},
        "srs_candidates": candidates,
    }
    create_callback = Mock()
    feedback = QgsFeedback()

    with pytest.raises(DataPreparationError):
        ResourceCreator.create_point_cloud_layer(
            _parent_group(connection),
            "source.copc.laz",
            "Cloud",
            QgsCoordinateReferenceSystem(),
            Mock(),
            create_callback,
            feedback=feedback,
        )

    connection.post.assert_called_once_with(
        INSPECT_URL, params={"id": "upload"}, feedback=feedback
    )
    connection.delete.assert_called_once_with(
        "/api/component/file_upload/upload", feedback=feedback
    )
    create_callback.assert_not_called()


def test_project_with_point_cloud_stops_before_server_side_changes(
    qgis_app, monkeypatch
) -> None:
    connection = Mock()
    connection.has_support_for_feature.return_value = False
    layer = QgsPointCloudLayer("", "Cloud", "copc")
    root = QgsLayerTreeGroup("Root")
    root.addGroup("Nested").addLayer(layer)
    project = Mock()
    project.layerTreeRoot.return_value = root
    monkeypatch.setattr(QgsProject, "instance", lambda: project)
    job = QGISProjectUploader(
        "Project", _parent_group(connection), Mock(), None
    )
    create_group = Mock()
    monkeypatch.setattr(ResourceCreator, "create_group", create_group)
    prepare = Mock()
    monkeypatch.setattr(job, "prepareImportPointCloudFile", prepare)

    with pytest.raises(NgConnectError, match="point_cloud_layer"):
        job._do()

    connection.has_support_for_feature.assert_called_once_with(
        NgwServerFeature.POINT_CLOUD_LAYER, feedback=job._feedback
    )
    connection.post.assert_not_called()
    connection.tus_upload_file.assert_not_called()
    create_group.assert_not_called()
    prepare.assert_not_called()


def test_direct_point_cloud_upload_checks_support_before_preparing(
    qgis_app, monkeypatch
) -> None:
    connection = Mock()
    connection.has_support_for_feature.return_value = False
    parent = _parent_group(connection)
    layer = QgsPointCloudLayer("", "Cloud", "copc")
    job = QGISResourcesUploader([], parent, Mock())
    prepare = Mock()
    monkeypatch.setattr(job, "prepareImportPointCloudFile", prepare)

    with pytest.raises(NgConnectError, match="point_cloud_layer"):
        job.importQgsPointCloudLayer(layer, parent)

    connection.has_support_for_feature.assert_called_once_with(
        NgwServerFeature.POINT_CLOUD_LAYER, feedback=job._feedback
    )
    prepare.assert_not_called()
    connection.tus_upload_file.assert_not_called()


def test_batch_and_point_cloud_upload_share_one_capability_check(
    qgis_app, monkeypatch
) -> None:
    connection = Mock(connection_id="ngw")
    connection.has_support_for_feature.return_value = True
    parent = _parent_group(connection)
    layers = [
        QgsPointCloudLayer("", name, "copc") for name in ("First", "Second")
    ]
    root = QgsLayerTreeGroup("Root")
    for layer in layers:
        root.addLayer(layer)
    job = QGISResourcesUploader(root.children(), parent, Mock())
    prepared = Mock(upload_path=Path("source.copc.laz"))
    prepare = Mock(return_value=prepared)
    monkeypatch.setattr(job, "prepareImportPointCloudFile", prepare)
    create = Mock(return_value=Mock(resource_id=123))
    monkeypatch.setattr(ResourceCreator, "create_point_cloud_layer", create)
    monkeypatch.setattr(ResourceCreator, "resource_creation_metadata", Mock())

    job._check_quote()
    for layer in layers:
        assert (
            job.importQgsPointCloudLayer(layer, parent) is create.return_value
        )

    connection.has_support_for_feature.assert_called_once_with(
        NgwServerFeature.POINT_CLOUD_LAYER, feedback=job._feedback
    )
    connection.post.assert_called_once_with(
        "/api/component/resource/check_quota",
        {"point_cloud_layer": 2},
        feedback=job._feedback,
    )
    assert prepare.call_args_list == [call(layer) for layer in layers]
    assert prepared.cleanup.call_count == len(layers)
