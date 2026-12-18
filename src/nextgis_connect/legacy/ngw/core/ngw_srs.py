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

"""Coordinate reference systems of uploaded layers.

By default layers are uploaded in EPSG:3857. When the user chooses to
keep the CRS of layers, a layer is uploaded in its own CRS if the Web GIS
has that system under its EPSG code: the built-in systems (3857, 4326) and
the systems imported from the catalog have the EPSG code as id. Systems
created from a custom definition get internal ids (990001, ...) and are
not used.
"""

from typing import Any, Dict, FrozenSet, Iterable, List, Optional

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsMapLayer,
    QgsRasterLayer,
    QgsVectorLayer,
)

from nextgis_connect.platform.logging import logger

API_SRS_COLLECTION_URL = "/api/component/spatial_ref_sys/"
WEB_MERCATOR_SRS_ID = 3857

_epsg_codes_cache: Dict[str, FrozenSet[int]] = {}


def _cache_key(connection: Any) -> str:
    return f"{connection.connection_id}@{connection.server_url}"


def clear_srs_cache(connection: Optional[Any] = None) -> None:
    """Forget the cached systems of one connection, or of all of them."""
    if connection is None:
        _epsg_codes_cache.clear()
        return
    _epsg_codes_cache.pop(_cache_key(connection), None)


def web_gis_epsg_codes(
    connection: Any, *, refresh: bool = False
) -> FrozenSet[int]:
    """Return the EPSG codes of the systems the Web GIS has.

    The list is read once per connection, or again with ``refresh``. A
    failed request is logged and not cached, so a later call tries again.
    """
    key = _cache_key(connection)
    cached = _epsg_codes_cache.get(key)
    if cached is not None and not refresh:
        return cached

    try:
        response = connection.get(API_SRS_COLLECTION_URL)
        codes = frozenset(
            item["id"]
            for item in response
            if item.get("auth_name") == "EPSG"
            and isinstance(item.get("id"), int)
            and item.get("auth_srid") == item["id"]
        )
    except Exception:
        logger.exception(
            "Could not read the coordinate reference systems of the Web GIS"
        )
        return frozenset({WEB_MERCATOR_SRS_ID})

    _epsg_codes_cache[key] = codes
    return codes


def _epsg_code(crs: QgsCoordinateReferenceSystem) -> Optional[int]:
    authid = crs.authid()
    if authid.startswith("EPSG:") and authid[5:].isdigit():
        return int(authid[5:])
    return None


def find_srs_id(
    connection: Any, crs: Optional[QgsCoordinateReferenceSystem]
) -> Optional[int]:
    """Return the Web GIS system of ``crs``, or None if there is none.

    Systems are matched by EPSG code only. A CRS without EPSG code (for
    example a user-defined CRS) has no Web GIS system.
    """
    if crs is None or not crs.isValid():
        return None

    code = _epsg_code(crs)
    if code is None:
        return None
    if code == WEB_MERCATOR_SRS_ID:
        return WEB_MERCATOR_SRS_ID

    return code if code in web_gis_epsg_codes(connection) else None


def upload_crs(
    layer: Optional[QgsMapLayer],
) -> Optional[QgsCoordinateReferenceSystem]:
    """Return the CRS of a layer uploaded as a vector or raster layer.

    Returns None for layers uploaded in another way (tables without
    geometry, WMS layers, basemaps) and for layers without a valid CRS.
    """
    crs = None
    if isinstance(layer, QgsVectorLayer) and layer.isSpatial():
        crs = layer.sourceCrs()
    elif isinstance(layer, QgsRasterLayer) and layer.providerType() != "wms":
        crs = layer.crs()

    if crs is None or not crs.isValid():
        return None
    return crs


def layers_without_srs(
    connection: Any, layers: Iterable[Optional[QgsMapLayer]]
) -> List[QgsMapLayer]:
    """Return the layers whose CRS the Web GIS does not have.

    The systems are read again from the Web GIS, so that a system added
    since the last upload is found.
    """
    web_gis_epsg_codes(connection, refresh=True)

    result: List[QgsMapLayer] = []
    seen = set()
    for layer in layers:
        if layer is None or layer.id() in seen:
            continue
        seen.add(layer.id())

        crs = upload_crs(layer)
        if crs is not None and find_srs_id(connection, crs) is None:
            result.append(layer)
    return result
