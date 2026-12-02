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

from types import MethodType, SimpleNamespace
from unittest.mock import Mock, call

import pytest
from qgis.core import QgsCoordinateReferenceSystem, QgsPointCloudLayer

from nextgis_connect.legacy.ngw.core.ngw_point_cloud_layer import (
    NGWPointCloudLayer,
)
from nextgis_connect.legacy.shell.presentation.dock.ng_connect_dock import (
    NgConnectDock,
)
from nextgis_connect.platform.qgis.errors import NgConnectError


@pytest.mark.parametrize("failure", [None, "invalid source", "invalid CRS"])
def test_point_cloud_source_replacement_preserves_original_layer_on_failure(
    qgis_app, failure
) -> None:
    old_uri = "local.laz"
    new_uri = "https://example.test/api/resource/42/point_cloud.copc.laz"
    old_crs = QgsCoordinateReferenceSystem.fromEpsgId(4326)
    new_crs = QgsCoordinateReferenceSystem.fromEpsgId(3857)
    layer = Mock(spec=QgsPointCloudLayer)
    layer.source.return_value = old_uri
    layer.name.return_value = "Original"
    layer.providerType.return_value = "pdal"
    layer.crs.return_value = old_crs
    layer.isValid.return_value = True

    def set_source(uri, name, provider):
        layer.source.return_value = uri
        layer.name.return_value = name
        layer.providerType.return_value = provider
        layer.crs.return_value = (
            new_crs if uri == new_uri else QgsCoordinateReferenceSystem()
        )
        layer.isValid.return_value = (
            uri != new_uri or failure != "invalid source"
        )

    layer.setDataSource.side_effect = set_source
    resource = Mock(spec=NGWPointCloudLayer)
    resource.layer_params.return_value = (new_uri, "Uploaded", "copc")
    if failure == "invalid CRS":
        resource.apply_fallback_crs.side_effect = NgConnectError(
            "Invalid resource CRS"
        )

    set_properties = Mock()
    dock = SimpleNamespace(
        _NgConnectDock__set_ngw_layer_properties=set_properties,
        tr=lambda message: message,
    )
    dock._NgConnectDock__layer_source_info = MethodType(
        NgConnectDock._NgConnectDock__layer_source_info, dock
    )
    dock._NgConnectDock__set_layer_source = MethodType(
        NgConnectDock._NgConnectDock__set_layer_source, dock
    )
    replace = (
        NgConnectDock._NgConnectDock__replace_uploaded_point_cloud_layer_source
    )

    if failure is None:
        replace(dock, layer, resource, allow_credentials_in_url=False)
        layer.setDataSource.assert_called_once_with(
            new_uri, "Uploaded", "copc"
        )
        layer.setCrs.assert_not_called()
        resource.apply_fallback_crs.assert_called_once_with(layer)
        set_properties.assert_called_once_with(layer, resource)
    else:
        with pytest.raises(NgConnectError):
            replace(dock, layer, resource, allow_credentials_in_url=False)
        assert layer.setDataSource.call_args_list == [
            call(new_uri, "Uploaded", "copc"),
            call(old_uri, "Original", "pdal"),
        ]
        layer.setCrs.assert_called_once_with(old_crs)
        set_properties.assert_not_called()
        if failure == "invalid source":
            resource.apply_fallback_crs.assert_not_called()
