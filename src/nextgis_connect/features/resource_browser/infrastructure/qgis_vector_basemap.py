# NextGIS Connect
# Copyright (C) 2026  NextGIS
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, see <https://www.gnu.org/licenses/>.

import json
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin

from qgis.core import (
    QgsDataSourceUri,
    QgsNetworkAccessManager,
    QgsVectorTileLayer,
)
from qgis.PyQt.QtCore import QCoreApplication, QUrl
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

from nextgis_connect.platform.qgis.compat import (
    can_resolve_vector_tile_sources_from_style,
    is_mvt_supported,
)


def create_vector_basemap(
    name: str,
    style_url: str,
    z_min: Optional[int],
    z_max: Optional[int],
) -> Tuple[QgsVectorTileLayer, Optional[str]]:
    """Create a vector tile layer and apply the basemap style.

    :param name: Display name of the layer.
    :param style_url: URL of the basemap style JSON.
    :param z_min: Minimum zoom from the basemap resource, if specified.
    :param z_max: Maximum zoom from the basemap resource, if specified.
    :return: The styled layer and the name of the first source if others
        were skipped, otherwise the styled layer and ``None``.
    :raises RuntimeError: If QGIS cannot load the sources or style.
    """
    if not is_mvt_supported():
        # fmt: off
        raise RuntimeError(
            QCoreApplication.translate(
                "QgisVectorBasemap", "This QGIS build does not support vector tiles."
            )
        )
        # fmt: on

    source_uri, first_source = _build_source_uri(style_url, z_min, z_max)
    layer = QgsVectorTileLayer(source_uri, name)
    if not layer.isValid():
        raise RuntimeError(layer.error().summary())
    message, style_loaded = layer.loadDefaultStyle()
    if not style_loaded:
        raise RuntimeError(message)
    return layer, first_source


def _build_source_uri(
    style_url: str, z_min: Optional[int], z_max: Optional[int]
) -> Tuple[str, Optional[str]]:
    """Resolve the style sources and prepare the layer URI.

    :param style_url: URL of the basemap style JSON.
    :param z_min: Minimum zoom requested by the basemap, if specified.
    :param z_max: Maximum zoom requested by the basemap, if specified.
    :return: The encoded URI and the first source's name if the compatibility
        path skipped other sources, otherwise the encoded URI and ``None``.
    """
    uri = QgsDataSourceUri()
    uri.setParam("type", "xyz")
    uri.setParam("styleUrl", style_url)
    if can_resolve_vector_tile_sources_from_style():
        _set_zoom_limits(uri, z_min, z_max)
        return _resolve_style_sources(
            bytes(uri.encodedUri()).decode("utf-8")
        ), None

    source_name, source, source_count = _first_vector_source(style_url)
    tile_url, source_z_min, source_z_max = _read_vector_source(
        style_url, source_name, source
    )
    uri.setParam("url", tile_url)
    uri.setParam("urlName", source_name)
    if source_z_min is not None:
        z_min = source_z_min if z_min is None else max(z_min, source_z_min)
    if source_z_max is not None:
        z_max = source_z_max if z_max is None else min(z_max, source_z_max)
    _set_zoom_limits(uri, z_min, z_max)
    first_source = source_name if source_count > 1 else None
    return bytes(uri.encodedUri()).decode("utf-8"), first_source


def _set_zoom_limits(
    uri: QgsDataSourceUri, z_min: Optional[int], z_max: Optional[int]
) -> None:
    """Validate the zoom range and write the specified limits to the URI.

    :param uri: URI to update in place.
    :param z_min: Minimum zoom, or ``None`` to leave it unspecified.
    :param z_max: Maximum zoom, or ``None`` to leave it unspecified.
    :return: None.
    :raises RuntimeError: If the minimum zoom exceeds the maximum.
    """
    if z_min is not None and z_max is not None and z_min > z_max:
        # fmt: off
        raise RuntimeError(
            QCoreApplication.translate(
                "QgisVectorBasemap", "The vector tile zoom ranges do not overlap."
            )
        )
        # fmt: on
    if z_min is not None:
        uri.setParam("zmin", str(z_min))
    if z_max is not None:
        uri.setParam("zmax", str(z_max))


def _resolve_style_sources(source_uri: str) -> str:
    """Have QGIS add the style's vector tile sources to the URI.

    :param source_uri: Encoded URI with the style URL and no tile URLs.
    :return: Encoded URI containing the resolved tile sources.
    :raises RuntimeError: If QGIS did not resolve any sources.
    """
    from qgis.core import QgsVectorTileUtils

    source_uri = QgsVectorTileUtils.updateUriSources(source_uri)
    resolved_uri = QgsDataSourceUri()
    resolved_uri.setEncodedUri(source_uri)
    if not resolved_uri.param("url"):
        # fmt: off
        raise RuntimeError(
            QCoreApplication.translate(
                "QgisVectorBasemap",
                "Could not load the vector tile style or find its tile sources."
            )
        )
        # fmt: on
    return source_uri


def _first_vector_source(style_url: str) -> Tuple[str, Dict[str, Any], int]:
    """Select the first vector source in the order declared by the style.

    :param style_url: URL of the basemap style JSON.
    :return: The source name, its definition, and the number of vector sources.
    :raises RuntimeError: If the style cannot be read or has no vector sources.
    """
    style = _load_json_object(style_url)
    sources = style.get("sources")
    vector_sources = (
        [
            (name, source)
            for name, source in sources.items()
            if isinstance(source, dict) and source.get("type") == "vector"
        ]
        if isinstance(sources, dict)
        else []
    )
    if not vector_sources:
        # fmt: off
        raise RuntimeError(
            QCoreApplication.translate(
                "QgisVectorBasemap", "The style contains no vector tile sources."
            )
        )
        # fmt: on

    source_name, source = vector_sources[0]
    return source_name, source, len(vector_sources)


def _read_vector_source(
    style_url: str, source_name: str, source: Dict[str, Any]
) -> Tuple[str, Optional[int], Optional[int]]:
    """Read the tile URL and zoom limits from a source or its TileJSON.

    :param style_url: Style URL used to resolve relative source URLs.
    :param source_name: Source name used in diagnostics.
    :param source: Vector source definition from the style.
    :return: The tile URL template and optional minimum and maximum zoom levels.
    """
    tiles_url = style_url
    source_data = source
    if "tiles" not in source and isinstance(source.get("url"), str):
        tiles_url = urljoin(style_url, source["url"])
        source_data = _load_json_object(tiles_url)

    tile_url = _first_tile_url(
        tiles_url, source_name, source_data.get("tiles")
    )
    minimums = [
        zoom
        for zoom in (source.get("minzoom"), source_data.get("minzoom"))
        if type(zoom) is int
    ]
    maximums = [
        zoom
        for zoom in (source.get("maxzoom"), source_data.get("maxzoom"))
        if type(zoom) is int
    ]
    return (
        tile_url,
        max(minimums) if minimums else None,
        min(maximums) if maximums else None,
    )


def _first_tile_url(base_url: str, source_name: str, tiles: Any) -> str:
    """Resolve the first tile URL template advertised by the source.

    :param base_url: URL of the document that declares the tile templates.
    :param source_name: Source name used in diagnostics.
    :param tiles: Raw value of the source's ``tiles`` property.
    :return: The absolute tile URL template.
    :raises RuntimeError: If the first tile template is missing or invalid.
    """
    if (
        isinstance(tiles, list)
        and tiles
        and isinstance(tiles[0], str)
        and tiles[0]
    ):
        return urljoin(base_url, tiles[0])

    # fmt: off
    raise RuntimeError(
        QCoreApplication.translate(
            "QgisVectorBasemap", 'Vector tile source "{}" has no tile URL.'
        ).format(source_name)
    )
    # fmt: on


def _load_json_object(url: str) -> Dict[str, Any]:
    """Fetch and decode a style or TileJSON document using QGIS networking.

    :param url: URL of the JSON document.
    :return: The decoded JSON object.
    :raises RuntimeError: If the request fails or does not yield a JSON object.
    """
    response = QgsNetworkAccessManager.blockingGet(QNetworkRequest(QUrl(url)))
    if response.error() != QNetworkReply.NetworkError.NoError:
        raise RuntimeError(response.errorString())

    # fmt: off
    invalid_json = QCoreApplication.translate(
        "QgisVectorBasemap", "The vector tile style or TileJSON is not a JSON object."
    )
    # fmt: on
    try:
        document = json.loads(bytes(response.content()))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(invalid_json) from error
    if not isinstance(document, dict):
        raise RuntimeError(invalid_json)
    return document
