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

import sys
from typing import Dict
from unittest.mock import Mock

from qgis.PyQt.QtCore import QThread

from nextgis_connect.features.resource_browser.infrastructure import (
    qgis_resource_batch_layer as layer_module,
)
from nextgis_connect.features.resource_browser.infrastructure.qgis_resource_batch_layer import (
    BatchLayerId,
    QgisBatchLayerFactory,
    QgisLayerCreationParameters,
    QgisLayerCreatorTask,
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


def test_batch_creates_copc_on_gui_thread_without_3d(
    qgis_app, monkeypatch
) -> None:
    task_manager = Mock()
    task_manager.addTask.side_effect = AssertionError(
        "COPC creation must not start a worker task"
    )
    point_cloud = Mock()
    point_cloud.isValid.return_value = True
    creation_threads = []

    def create_point_cloud(uri, name, provider_key):
        assert (uri, name, provider_key) == (
            "sample.copc.laz",
            "Cloud",
            "copc",
        )
        creation_threads.append(QThread.currentThread())
        return point_cloud

    monkeypatch.setitem(sys.modules, "qgis._3d", None)
    monkeypatch.setattr(layer_module, "QgsPointCloudLayer", create_point_cloud)

    layers = QgisBatchLayerFactory(task_manager).create(
        {1: QgisLayerCreationParameters("sample.copc.laz", "Cloud", "copc")}
    )

    assert layers == {1: point_cloud}
    assert creation_threads == [qgis_app.thread()]
    task_manager.addTask.assert_not_called()
    point_cloud.setRenderer3D.assert_not_called()
