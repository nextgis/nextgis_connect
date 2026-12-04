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
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsLayerTreeRegistryBridge,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsRectangle,
)
from qgis.PyQt.QtGui import QStandardItem, QStandardItemModel

from nextgis_connect.features.resource_browser.application import (
    ResourceImportCancelledError,
)
from nextgis_connect.features.resource_browser.domain import (
    ResourceBatchImportStatus,
)
from nextgis_connect.features.resource_browser.infrastructure import (
    qgis_resource_batch_import as batch_import,
)
from nextgis_connect.legacy.ngw.core import (
    NGWGroupResource,
    NGWRasterMosaic,
    NGWRasterStyle,
    NGWWebMap,
)
from nextgis_connect.legacy.tree_widget.item import QNGWResourceItem
from nextgis_connect.platform.qgis.errors import ResourcePermissionError


class _ResourceModel(QStandardItemModel):
    """Provide an already loaded resource tree without a server."""

    def __init__(self) -> None:
        super().__init__()
        self.items = {}
        self.forbidden_ids = set()
        self.factory = mock.Mock()
        self.factory.connection.server_url = "https://example.invalid/"
        self.factory.connection.connection_id = "test-connection"
        self.connection = self.factory.connection.connection
        self.connection.id = self.factory.connection.connection_id
        self.connection.url = self.factory.connection.server_url
        self.connection.domain_uuid = "test-instance"
        self.connection.auth_config_id = "testcfg"
        self.interaction = mock.Mock()
        self.interaction.should_skip_after_error.return_value = False
        self.notifier = mock.Mock()

    def add_resource(
        self,
        resource_type,
        resource_id,
        name,
        *,
        parent=None,
        interfaces=(),
        extra=None,
    ):
        data = {
            "resource": {
                "id": resource_id,
                "cls": resource_type.type_id,
                "display_name": name,
                "description": None,
                "parent": None,
                "owner_user": None,
                "children": False,
                "interfaces": list(interfaces),
            },
            **(extra or {}),
        }
        item = QStandardItem()
        item.setData(
            resource_type(self.factory, data), QNGWResourceItem.NGWResourceRole
        )
        container = self if parent is None else self.items[parent]
        container.appendRow(item)
        self.items[resource_id] = item

    def index_from_id(self, resource_id):
        return self.items[resource_id].index()

    def resource(self, resource_id):
        item = self.items.get(resource_id)
        if item is None:
            return None
        return item.data(QNGWResourceItem.NGWResourceRole)

    def children_resources(self, resource_id):
        item = self.items[resource_id]
        return [
            item.child(row).data(QNGWResourceItem.NGWResourceRole)
            for row in range(item.rowCount())
        ]

    def is_forbidden(self, resource_id):
        return resource_id in self.forbidden_ids

    def import_resource(self, resource_id):
        project = QgsProject.instance()
        insertion_point = QgsLayerTreeRegistryBridge.InsertionPoint(
            project.layerTreeRoot(), 0
        )
        return batch_import.QgisResourceBatchImporter(
            self,
            self.index_from_id(resource_id),
            insertion_point,
            self.interaction,
        ).execute()


@pytest.fixture
def resource_model(qgis_app, monkeypatch):
    project = QgsProject.instance()
    project.clear()
    model = _ResourceModel()
    interface = mock.Mock(
        task_manager=qgis_app.taskManager(), notifier=model.notifier
    )
    connections_manager = mock.Mock()
    connections_manager.connection.return_value = model.connection
    monkeypatch.setattr(
        batch_import.NgConnectInterface, "instance", lambda: interface
    )
    monkeypatch.setattr(
        batch_import, "NgwConnectionsManager", lambda: connections_manager
    )
    monkeypatch.setattr(batch_import, "iface", None)
    yield model
    project.clear()


def _xyz_parameters(layer):
    assert isinstance(layer, QgsRasterLayer)
    assert layer.isValid()
    return (
        QgsProviderRegistry.instance()
        .providerMetadata("wms")
        .decodeUri(layer.source())
    )


def _render_resource(layer) -> int:
    query = urlsplit(_xyz_parameters(layer)["url"]).query
    return int(parse_qs(query)["resource"][0])


def test_mosaic_without_styles_reports_error(resource_model) -> None:
    resource_model.add_resource(NGWRasterMosaic, 100, "Mosaic")

    result = resource_model.import_resource(100)

    assert result.status == ResourceBatchImportStatus.FAILED
    assert not QgsProject.instance().mapLayers()
    resource_model.interaction.select_default_style.assert_not_called()
    resource_model.interaction.should_skip_after_error.assert_called_once()
    error, context, can_skip = (
        resource_model.interaction.should_skip_after_error.call_args.args
    )
    assert not can_skip
    assert context.display_name == "Mosaic"
    assert "A raster style is required" in error.user_message


def test_single_style_mosaic_uses_xyz_auth_and_mosaic_extent(
    resource_model,
) -> None:
    resource_model.add_resource(
        NGWRasterMosaic, 100, "Mosaic", interfaces=("IBboxLayer",)
    )
    resource_model.add_resource(NGWRasterStyle, 101, "Style", parent=100)
    resource_model.factory.connection.get.return_value = {
        "extent": {
            "minLon": 36.8,
            "minLat": 55.1,
            "maxLon": 37.2,
            "maxLat": 55.4,
        }
    }

    result = resource_model.import_resource(100)

    assert result.status == ResourceBatchImportStatus.SUCCEEDED
    resource_model.interaction.select_default_style.assert_not_called()
    (layer_id,) = result.added_layer_ids
    project = QgsProject.instance()
    layer = project.mapLayer(layer_id)
    parameters = _xyz_parameters(layer)
    assert parameters["authcfg"] == "testcfg"
    assert parameters["url"] == (
        "https://example.invalid/api/component/render/tile?"
        "resource=101&nd=204&z={z}&x={x}&y={y}"
    )
    assert layer.customProperty("ngw_resource_id") == 100
    assert layer.customProperty("ngw_connection_id") == "test-connection"
    assert layer.customProperty("ngw_instance_id") == "test-instance"
    resource_model.factory.connection.get.assert_called_once_with(
        "/api/resource/100/extent"
    )
    transform = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), layer.crs(), project
    )
    expected_extent = transform.transformBoundingBox(
        QgsRectangle(36.8, 55.1, 37.2, 55.4)
    )
    assert layer.extent() == expected_extent


@pytest.mark.parametrize("cancel", [False, True])
def test_selecting_a_mosaic_style(resource_model, cancel) -> None:
    resource_model.add_resource(NGWRasterMosaic, 100, "Mosaic")
    resource_model.add_resource(NGWRasterStyle, 101, "First", parent=100)
    resource_model.add_resource(NGWRasterStyle, 102, "Second", parent=100)
    chooser = resource_model.interaction.select_default_style
    if cancel:
        chooser.side_effect = ResourceImportCancelledError
    else:
        chooser.return_value = 102

    result = resource_model.import_resource(100)

    chooser.assert_called_once()
    project = QgsProject.instance()
    if cancel:
        assert result.status == ResourceBatchImportStatus.CANCELLED
        assert not project.mapLayers()
    else:
        assert result.status == ResourceBatchImportStatus.SUCCEEDED
        (layer_id,) = result.added_layer_ids
        assert _render_resource(project.mapLayer(layer_id)) == 102


def test_importing_a_group_with_two_mosaics(resource_model) -> None:
    resource_model.add_resource(NGWGroupResource, 90, "Mosaics")
    resource_model.add_resource(NGWRasterMosaic, 100, "First", parent=90)
    resource_model.add_resource(NGWRasterMosaic, 200, "Second", parent=90)
    resource_model.add_resource(NGWRasterStyle, 101, "Style", parent=100)
    resource_model.add_resource(NGWRasterStyle, 201, "Style", parent=200)

    result = resource_model.import_resource(90)

    assert result.status == ResourceBatchImportStatus.SUCCEEDED
    root = QgsProject.instance().layerTreeRoot()
    group = root.findGroup("Mosaics")
    assert group is not None
    layers = group.findLayers()
    assert [
        (node.name(), _render_resource(node.layer())) for node in layers
    ] == [
        ("First", 101),
        ("Second", 201),
    ]
    assert set(result.added_layer_ids) == {node.layerId() for node in layers}


@pytest.mark.parametrize("first_style_forbidden", [False, True])
def test_webmap_import_uses_each_mosaic_layers_own_style(
    resource_model, first_style_forbidden
) -> None:
    resource_model.add_resource(NGWRasterMosaic, 100, "Mosaic")
    resource_model.add_resource(NGWRasterStyle, 101, "First style", parent=100)
    resource_model.add_resource(
        NGWRasterStyle, 102, "Second style", parent=100
    )
    children = [
        {
            "item_type": "layer",
            "style_parent_id": 100,
            "layer_style_id": style_id,
            "display_name": f"Layer {style_id}",
            "layer_enabled": True,
            "layer_opacity": 0.4,
        }
        for style_id in (101, 102)
    ]
    resource_model.add_resource(
        NGWWebMap,
        200,
        "Web map",
        extra={"webmap": {"root_item": {"children": children}}},
    )
    if first_style_forbidden:
        resource_model.forbidden_ids.add(101)
        resource_model.interaction.should_skip_after_error.return_value = True

    result = resource_model.import_resource(200)

    assert result.status == ResourceBatchImportStatus.SUCCEEDED
    resource_model.interaction.select_default_style.assert_not_called()
    skip = resource_model.interaction.should_skip_after_error
    if first_style_forbidden:
        skip.assert_called_once()
        error, context, can_skip = skip.call_args.args
        assert isinstance(error, ResourcePermissionError)
        assert context.display_name == "Layer 101"
        assert can_skip
    else:
        skip.assert_not_called()
    project = QgsProject.instance()
    group = project.layerTreeRoot().findGroup("Web map")
    assert group is not None
    layers = group.findLayers()
    expected_ids = [102] if first_style_forbidden else [101, 102]
    assert [_render_resource(node.layer()) for node in layers] == expected_ids
    assert all(node.layer().opacity() == pytest.approx(0.4) for node in layers)
    assert (
        set(result.added_layer_ids)
        == set(project.mapLayers())
        == {node.layerId() for node in layers}
    )
