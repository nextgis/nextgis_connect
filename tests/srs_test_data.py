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

"""Spatial reference systems of a test Web GIS."""

from typing import Any, Dict, List, Optional
from unittest import mock

from nextgis_connect.legacy.ngw.core.ngw_srs import API_SRS_COLLECTION_URL

# EPSG:7791 (RDN2008 / UTM zone 32N) created from a custom definition
CUSTOM_SRS_ID = 990001


def srs_catalog_response() -> List[Dict[str, Any]]:
    """Built-in systems, EPSG:7792 imported from the catalog and a custom
    system."""
    return [
        {
            "id": 4326,
            "display_name": "WGS 84 / Lon-lat (EPSG:4326)",
            "auth_name": "EPSG",
            "auth_srid": 4326,
        },
        {
            "id": 3857,
            "display_name": "WGS 84 / Pseudo-Mercator (EPSG:3857)",
            "auth_name": "EPSG",
            "auth_srid": 3857,
        },
        {
            "id": 7792,
            "display_name": "RDN2008 / UTM zone 33N (EPSG:7792)",
            "auth_name": "EPSG",
            "auth_srid": 7792,
        },
        {
            "id": CUSTOM_SRS_ID,
            "display_name": "RDN2008 / UTM zone 32N",
            "auth_name": None,
            "auth_srid": None,
        },
    ]


def web_gis_connection(
    catalog: Optional[List[Dict[str, Any]]] = None,
) -> mock.Mock:
    """Return a connection whose ``get`` answers the systems request."""
    response = srs_catalog_response() if catalog is None else catalog

    connection = mock.Mock()
    connection.connection_id = "test-connection"
    connection.server_url = "https://example.test/"
    connection.tus_upload_file.return_value = {"id": "upload"}
    fallback = connection.get.return_value

    def get(url, *args, **kwargs):
        del args, kwargs
        if url == API_SRS_COLLECTION_URL:
            return response
        return fallback

    connection.get.side_effect = get
    return connection


def catalog_requests(connection: mock.Mock) -> int:
    return sum(
        1
        for call in connection.get.call_args_list
        if call.args and call.args[0] == API_SRS_COLLECTION_URL
    )
