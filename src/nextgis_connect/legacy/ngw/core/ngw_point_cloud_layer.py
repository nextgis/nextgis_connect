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

from enum import Enum, auto
from typing import Optional, Tuple
from urllib.parse import ParseResult, urljoin, urlparse

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsPointCloudLayer,
    QgsProviderMetadata,
    QgsProviderRegistry,
)
from qgis.PyQt.QtCore import QCoreApplication

from nextgis_connect.legacy.ngw_connection.application.connections_manager import (
    NgwConnectionsManager,
)
from nextgis_connect.legacy.ngw_connection.domain.connection import (
    NgwConnection,
)
from nextgis_connect.platform.qgis.compat import is_copc_authcfg_supported
from nextgis_connect.platform.qgis.errors import ErrorCode, NgConnectError

from .ngw_resource import NGWResource
from .point_cloud_srs import SRS_COLLECTION_URL


class _CopcAuthentication(Enum):
    ANONYMOUS = auto()
    AUTH_CONFIG = auto()
    URL_CREDENTIALS = auto()
    UNSUPPORTED = auto()


class NGWPointCloudLayer(NGWResource):
    """Represent an NGW point-cloud layer exposed as a remote COPC source."""

    type_id = "point_cloud_layer"
    type_title = "NGW Point Cloud Layer"

    @property
    def needs_credentials_in_url(self) -> bool:
        """Return whether opening this source requires consent to URL credentials."""
        provider_metadata = QgsProviderRegistry.instance().providerMetadata(
            "copc"
        )
        if provider_metadata is None:
            return False

        connection = self._connection()
        if connection is None:
            return False

        url = self._copc_url(connection)
        return (
            url.scheme == "https"
            and self._authentication(connection, url, provider_metadata)
            is _CopcAuthentication.URL_CREDENTIALS
        )

    def layer_params(
        self,
        *,
        allow_credentials_in_url: bool = False,
    ) -> Tuple[str, str, str]:
        """Return source parameters for a QGIS COPC layer.

        :param allow_credentials_in_url: Whether the layer source may contain
            credentials in its URL.
        :return: Encoded COPC URI, display name, and provider key.
        :raises NgConnectError: If the QGIS COPC provider is unavailable or cannot
            authenticate the layer.
        :raises RuntimeError: If the NGW connection is unavailable.
        """
        provider_metadata = QgsProviderRegistry.instance().providerMetadata(
            "copc"
        )
        if provider_metadata is None:
            # fmt: off
            raise NgConnectError(
                "QGIS COPC provider is unavailable",
                user_message=QCoreApplication.translate(
                    "NGWPointCloudLayer",
                    "This QGIS installation does not support point-cloud layers."
                ),
                code=ErrorCode.AddingError,
            )
            # fmt: on

        connection = self._connection()
        if connection is None:
            raise RuntimeError("NextGIS Web connection is unavailable")

        url = self._copc_url(connection)
        uri_config = {"path": url.geturl()}
        authentication = self._authentication(
            connection, url, provider_metadata
        )
        if authentication is _CopcAuthentication.UNSUPPORTED:
            # fmt: off
            raise NgConnectError(
                "COPC provider does not support the configured authentication method",
                user_message=QCoreApplication.translate(
                    "NGWPointCloudLayer",
                    "This QGIS version cannot add point-cloud layers using "
                    "this authentication method. Use Basic authentication or "
                    "update QGIS."
                ),
                code=ErrorCode.AddingError,
            )
            # fmt: on

        if authentication is _CopcAuthentication.URL_CREDENTIALS:
            uri_config["path"] = self._url_with_credentials(
                connection, url, allow_credentials_in_url
            )
        elif authentication is _CopcAuthentication.AUTH_CONFIG:
            connection.update_uri_config(uri_config)

        resource_uri = provider_metadata.encodeUri(uri_config)
        return resource_uri, self.display_name, "copc"

    def apply_fallback_crs(self, layer: QgsPointCloudLayer) -> None:
        """Assign the resource's SRS if the COPC provider reports no valid CRS.

        :param layer: Valid QGIS point-cloud layer backed by this resource.
        :return: None. Any fallback CRS is assigned to the layer in place.
        :raises NgConnectError: If the fallback SRS cannot be fetched or does
            not define a valid CRS.
        """
        if layer.dataProvider().crs().isValid():
            return

        srs = self._json.get(self.type_id, {}).get("srs")
        if srs is not None:
            srs_id = srs["id"]
            definition = self.connection.get(f"{SRS_COLLECTION_URL}{srs_id}")
            crs = QgsCoordinateReferenceSystem.fromWkt(definition["wkt"])
            if crs.isValid():
                layer.setCrs(crs)
                return

        # fmt: off
        message = QCoreApplication.translate(
            "NGWPointCloudLayer",
            'Could not determine the coordinate system of point-cloud layer "{}".'
        ).format(layer.name())
        # fmt: on
        raise NgConnectError(user_message=message, code=ErrorCode.AddingError)

    def _connection(self) -> Optional[NgwConnection]:
        return NgwConnectionsManager().connection(self.connection_id)

    def _copc_url(self, connection: NgwConnection) -> ParseResult:
        api_url = urljoin(connection.url, self.get_relative_api_url())
        return urlparse(f"{api_url}/point_cloud.copc.laz")

    @staticmethod
    def _authentication(
        connection: NgwConnection,
        url: ParseResult,
        provider_metadata: QgsProviderMetadata,
    ) -> _CopcAuthentication:
        if url.username is not None:
            return _CopcAuthentication.URL_CREDENTIALS
        if connection.auth_config_id is None:
            return _CopcAuthentication.ANONYMOUS
        if is_copc_authcfg_supported(provider_metadata):
            return _CopcAuthentication.AUTH_CONFIG
        if connection.method == "Basic":
            return _CopcAuthentication.URL_CREDENTIALS
        return _CopcAuthentication.UNSUPPORTED

    @staticmethod
    def _url_with_credentials(
        connection: NgwConnection,
        url: ParseResult,
        allow_credentials_in_url: bool,
    ) -> str:
        if url.scheme != "https":
            # fmt: off
            raise NgConnectError(
                "Refusing to use credentials in a non-HTTPS COPC URL",
                user_message=QCoreApplication.translate(
                    "NGWPointCloudLayer",
                    "A secure HTTPS connection is required to add an "
                    "authenticated point-cloud layer."
                ),
                code=ErrorCode.AddingError,
            )
            # fmt: on

        if not allow_credentials_in_url:
            # fmt: off
            raise NgConnectError(
                "Embedding Basic credentials in the COPC URL was not confirmed",
                user_message=QCoreApplication.translate(
                    "NGWPointCloudLayer",
                    "Adding this point-cloud layer requires storing credentials "
                    "in its source URL."
                ),
                code=ErrorCode.AddingError,
            )
            # fmt: on

        copc_url = url.geturl()
        if url.username is not None:
            return copc_url

        authenticated_url = connection.url_with_credentials(copc_url)
        if authenticated_url == copc_url:
            # fmt: off
            raise NgConnectError(
                "Could not load Basic credentials for the COPC URL",
                user_message=QCoreApplication.translate(
                    "NGWPointCloudLayer",
                    "Could not load credentials for the point-cloud layer."
                ),
                code=ErrorCode.AddingError,
            )
            # fmt: on

        return authenticated_url
