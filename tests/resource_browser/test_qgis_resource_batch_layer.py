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

import importlib.util
import json
from pathlib import Path
from typing import Dict

import pytest
from qgis import core as qgis_core
from qgis.core import QgsDataSourceUri

from nextgis_connect.features.resource_browser.infrastructure import (
    qgis_resource_batch_layer as layer_module,
)
from nextgis_connect.features.resource_browser.infrastructure import (
    qgis_vector_basemap,
)
from nextgis_connect.features.resource_browser.infrastructure.qgis_resource_batch_layer import (
    BatchLayerId,
    QgisLayerCreationParameters,
    QgisLayerCreatorTask,
    VectorBasemapCreationParameters,
)
from nextgis_connect.platform.qgis.compat import (
    can_resolve_vector_tile_sources_from_style,
    is_mvt_supported,
)


def test_layer_creator_stops_after_cancellation(qgis_app, monkeypatch) -> None:
    del qgis_app
    created_layer_names = []
    task = None

    class _CancelingLayer:
        def __init__(self, uri: str, name: str, provider_key: str) -> None:
            del uri, provider_key
            created_layer_names.append(name)
            task.cancel()

        def setParent(self, parent) -> None:
            del parent

        def moveToThread(self, thread) -> None:
            del thread

    monkeypatch.setattr(layer_module, "QgsVectorLayer", _CancelingLayer)
    parameters: Dict[BatchLayerId, QgisLayerCreationParameters] = {
        1: QgisLayerCreationParameters("uri-1", "First", "ogr"),
        2: QgisLayerCreationParameters("uri-2", "Second", "ogr"),
    }
    task = QgisLayerCreatorTask(parameters)

    assert task.run() is False
    assert list(task.layers) == [1]
    assert created_layer_names == ["First"]


_OSM_TILES = "https://example.test/osm/{z}/{x}/{y}"
_LANDCOVER_TILES = "https://example.test/landcover/{z}/{x}/{y}"


@pytest.fixture
def basemap_style_url(qgis_app, tmp_path: Path) -> str:
    if not is_mvt_supported():
        pytest.skip("QGIS vector tile support is unavailable")

    style = {
        "version": 8,
        "sources": {
            "osm": {"type": "vector", "tiles": [_OSM_TILES], "maxzoom": 13},
            "landcover": {"type": "vector", "tiles": [_LANDCOVER_TILES]},
        },
        "layers": [
            {
                "id": "water",
                "type": "fill",
                "source": "osm",
                "source-layer": "water",
                "paint": {"fill-color": "#123456"},
            },
            {
                "id": "land",
                "type": "fill",
                "source": "landcover",
                "source-layer": "land",
                "paint": {"fill-color": "#654321"},
            },
        ],
    }
    style_file = tmp_path / "style.json"
    style_file.write_text(json.dumps(style), encoding="utf-8")
    return style_file.as_uri()


def test_layer_creator_keeps_both_vector_basemap_sources(
    basemap_style_url: str,
) -> None:
    if not can_resolve_vector_tile_sources_from_style():
        pytest.skip("QGIS cannot resolve multiple style sources")

    parameters = VectorBasemapCreationParameters(
        basemap_style_url, "Basemap", 0, 14
    )
    task = QgisLayerCreatorTask({1: parameters})

    assert task.run()
    assert not task.result.errors
    assert not task.result.partial_basemaps
    layer = task.layers[1]
    assert isinstance(layer, qgis_core.QgsVectorTileLayer)
    assert layer.isValid()
    uri = QgsDataSourceUri()
    uri.setEncodedUri(layer.source())
    assert uri.param("styleUrl") == basemap_style_url
    assert {uri.param("url"), uri.param("url_2")} == {
        _OSM_TILES,
        _LANDCOVER_TILES,
    }


def test_layer_creator_uses_first_basemap_source_without_qgis_style_resolver(
    basemap_style_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(qgis_core, "QgsVectorTileUtils", raising=False)
    # Execute a fresh copy; the usual module was imported during test collection.
    spec = importlib.util.spec_from_file_location(
        "_legacy_qgis_vector_basemap_test", qgis_vector_basemap.__file__
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        layer_module, "create_vector_basemap", module.create_vector_basemap
    )
    parameters = VectorBasemapCreationParameters(
        basemap_style_url, "Basemap", 0, 14
    )
    task = QgisLayerCreatorTask({1: parameters})

    assert task.run()
    assert not task.result.errors
    assert task.result.partial_basemaps == {1: "osm"}
    layer = task.layers[1]
    assert isinstance(layer, qgis_core.QgsVectorTileLayer)
    assert layer.isValid()
    uri = QgsDataSourceUri()
    uri.setEncodedUri(layer.source())
    assert uri.param("styleUrl") == basemap_style_url
    assert uri.param("url") == _OSM_TILES
    assert not uri.param("url_2")
    assert uri.param("zmax") == "13"
