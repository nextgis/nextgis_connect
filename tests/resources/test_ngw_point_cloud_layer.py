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

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qgis.core import QgsCoordinateReferenceSystem

from nextgis_connect.features.resource_browser.application import (
    ResourceImportCancelledError,
)
from nextgis_connect.features.resource_browser.infrastructure.qgis_resource_batch_import import (
    QgisResourceBatchImporter,
)
from nextgis_connect.legacy.ngw.core import ngw_point_cloud_layer
from nextgis_connect.legacy.ngw.core.ngw_point_cloud_layer import (
    NGWPointCloudLayer,
)
from nextgis_connect.legacy.ngw.core.ngw_resource_factory import (
    NGWResourceFactory,
)
from nextgis_connect.platform.qgis.errors import NgConnectError


def _point_cloud_resource() -> NGWPointCloudLayer:
    factory = NGWResourceFactory(Mock(connection_id="connection-1"))
    resource = factory.get_resource_by_json(
        {
            "resource": {
                "id": 42,
                "cls": "point_cloud_layer",
                "display_name": "Cloud",
                "parent": {"id": 1},
                "owner_user": {"id": 1},
            },
            "point_cloud_layer": {"srs": {"id": 789}},
        },
    )
    assert isinstance(resource, NGWPointCloudLayer)
    return resource


class _CopcProviderMetadata:
    def __init__(self, *, supports_authcfg: bool) -> None:
        self.supports_authcfg = supports_authcfg

    def encodeUri(self, parts: dict) -> str:
        path = parts["path"]
        if self.supports_authcfg and parts.get("authcfg"):
            return f"{path} authcfg='{parts['authcfg']}'"
        return path

    @staticmethod
    def decodeUri(uri: str) -> dict:
        path, _, authcfg = uri.partition(" authcfg=")
        return {"path": path, "authcfg": authcfg.strip("'")}


def _mock_copc_connection(monkeypatch, *, supports_authcfg: bool) -> Mock:
    metadata = _CopcProviderMetadata(supports_authcfg=supports_authcfg)
    registry = Mock()
    registry.providerMetadata.return_value = metadata
    monkeypatch.setattr(
        ngw_point_cloud_layer,
        "QgsProviderRegistry",
        SimpleNamespace(instance=lambda: registry),
    )
    connection = Mock(
        url="https://example.test", auth_config_id="auth123", method="Basic"
    )
    connection.url_with_credentials.side_effect = lambda url: url.replace(
        "https://", "https://test-user:test-password@"
    )
    connection.update_uri_config.side_effect = lambda parts: parts.update(
        authcfg=connection.auth_config_id
    )
    manager = Mock()
    manager.connection.return_value = connection
    monkeypatch.setattr(
        ngw_point_cloud_layer, "NgwConnectionsManager", lambda: manager
    )
    return connection


def test_point_cloud_provider_with_authcfg_preserves_auth_configuration(
    qgis_app, monkeypatch
) -> None:
    connection = _mock_copc_connection(monkeypatch, supports_authcfg=True)
    resource = _point_cloud_resource()

    assert not resource.needs_credentials_in_url
    assert resource.layer_params() == (
        "https://example.test/api/resource/42/point_cloud.copc.laz authcfg='auth123'",
        "Cloud",
        "copc",
    )
    connection.url_with_credentials.assert_not_called()


def test_legacy_copc_provider_requires_consent_before_adding_basic_credentials(
    qgis_app, monkeypatch
) -> None:
    connection = _mock_copc_connection(monkeypatch, supports_authcfg=False)
    resource = _point_cloud_resource()

    assert resource.needs_credentials_in_url
    with pytest.raises(NgConnectError, match="was not confirmed"):
        resource.layer_params()
    connection.url_with_credentials.assert_not_called()

    uri, _, _ = resource.layer_params(allow_credentials_in_url=True)

    assert (
        uri
        == "https://test-user:test-password@example.test/api/resource/42/point_cloud.copc.laz"
    )
    connection.update_uri_config.assert_not_called()


@pytest.mark.parametrize(
    ("url", "method", "message"),
    [
        ("http://example.test", "Basic", "non-HTTPS"),
        ("https://example.test", "OAuth2", "does not support"),
    ],
)
def test_legacy_copc_provider_does_not_embed_credentials_for_unsupported_auth(
    qgis_app, monkeypatch, url, method, message
) -> None:
    connection = _mock_copc_connection(monkeypatch, supports_authcfg=False)
    connection.url = url
    connection.method = method

    with pytest.raises(NgConnectError, match=message):
        _point_cloud_resource().layer_params(allow_credentials_in_url=True)

    connection.url_with_credentials.assert_not_called()


@pytest.mark.parametrize("batch", [False, True])
def test_import_does_not_open_copc_layer_when_credentials_in_url_are_declined(
    batch,
) -> None:
    resource = Mock(spec=NGWPointCloudLayer)
    resource.needs_credentials_in_url = True
    resource.resource_id = 42
    resource.display_name = "Cloud"
    interaction = Mock()
    interaction.confirm_point_cloud_credentials_in_url.return_value = False
    skipped_resources = set()
    warnings = []
    importer = SimpleNamespace(
        _QgisResourceBatchImporter__interaction=interaction,
        _QgisResourceBatchImporter__is_mass_adding=batch,
        _QgisResourceBatchImporter__skipped_resources=skipped_resources,
        _QgisResourceBatchImporter__warnings=warnings,
        tr=lambda message: message,
    )
    collect = QgisResourceBatchImporter._QgisResourceBatchImporter__collect_params_for_point_cloud_layer

    if batch:
        assert collect(importer, resource) == ("", "", "")
        assert skipped_resources == {42}
        assert len(warnings) == 1
    else:
        with pytest.raises(ResourceImportCancelledError):
            collect(importer, resource)

    interaction.confirm_point_cloud_credentials_in_url.assert_called_once_with()
    resource.layer_params.assert_not_called()


@pytest.mark.parametrize("with_embedded_crs", [True, False])
def test_import_uses_registered_srs_only_when_provider_has_no_crs(
    qgis_app, with_embedded_crs
) -> None:
    resource = _point_cloud_resource()
    registered_crs = QgsCoordinateReferenceSystem.fromEpsgId(4326)
    provider_crs = (
        QgsCoordinateReferenceSystem.fromEpsgId(3857)
        if with_embedded_crs
        else QgsCoordinateReferenceSystem()
    )
    resource.connection.get.return_value = {"wkt": registered_crs.toWkt()}
    layer = Mock()
    layer.dataProvider.return_value.crs.return_value = provider_crs

    resource.apply_fallback_crs(layer)

    if with_embedded_crs:
        resource.connection.get.assert_not_called()
        layer.setCrs.assert_not_called()
    else:
        resource.connection.get.assert_called_once_with(
            "/api/component/spatial_ref_sys/789"
        )
        layer.setCrs.assert_called_once_with(registered_crs)
