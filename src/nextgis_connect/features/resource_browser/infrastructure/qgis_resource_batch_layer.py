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

from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional, Tuple, Union

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsMapLayer,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsTask,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QEventLoop, QModelIndex

from nextgis_connect.features.resource_browser.infrastructure.qgis_vector_basemap import (
    create_vector_basemap,
)
from nextgis_connect.legacy.detached_editing.utils import is_ngw_container
from nextgis_connect.platform.logging import logger
from nextgis_connect.platform.tasks import NgConnectTask

BatchLayerId = Union[QModelIndex, int]


@dataclass(frozen=True)
class QgisLayerCreationParameters:
    """Store the arguments for a layer with a ready provider URI."""

    uri: str
    name: str
    provider_key: str

    @property
    def is_empty(self) -> bool:
        return self.provider_key == ""

    def as_arguments(self) -> Tuple[str, str, str]:
        return self.uri, self.name, self.provider_key


@dataclass(frozen=True)
class VectorBasemapCreationParameters:
    """Describe a basemap whose tile sources must be resolved from its style."""

    style_url: str
    name: str
    z_min: Optional[int]
    z_max: Optional[int]


BatchLayerCreationParameters = Union[
    QgisLayerCreationParameters, VectorBasemapCreationParameters
]


@dataclass
class QgisBatchLayerResult:
    """Keep the created layers and per-layer diagnostics for the importer."""

    layers: Dict[BatchLayerId, QgsMapLayer] = field(default_factory=dict)
    errors: Dict[BatchLayerId, Exception] = field(default_factory=dict)
    partial_basemaps: Dict[BatchLayerId, str] = field(default_factory=dict)


class QgisLayerCreatorTask(NgConnectTask):
    """Construct QGIS layers away from the GUI thread."""

    _VECTOR_PROVIDERS = ("ogr", "wfs", "oapif", "postgres")

    def __init__(
        self,
        parameters: Mapping[BatchLayerId, BatchLayerCreationParameters],
    ) -> None:
        super().__init__(QgsTask.Flag.CanCancel)
        self._parameters = dict(parameters)
        self.result = QgisBatchLayerResult()

    @property
    def layers(self) -> Dict[BatchLayerId, QgsMapLayer]:
        return self.result.layers

    def run(self) -> bool:
        """Create layers in the worker thread and transfer them to the GUI thread.

        :return: ``False`` if the batch was cancelled, otherwise ``True``.
            Individual creation errors are stored in the result.
        """
        super().run()
        main_thread = QgsApplication.instance().thread()
        count = len(self._parameters)

        for i, (insertion_id, parameters) in enumerate(
            self._parameters.items()
        ):
            if self.isCanceled():
                return False

            counter = f"[{i + 1}/{count}] " if count > 1 else ""
            provider_key = (
                parameters.provider_key
                if isinstance(parameters, QgisLayerCreationParameters)
                else "vectortile"
            )
            logger.debug(
                f'{counter}Creating {provider_key} layer "{parameters.name}"'
            )

            if isinstance(parameters, VectorBasemapCreationParameters):
                layer = self._create_vector_basemap(insertion_id, parameters)
                if layer is None:
                    continue
            elif parameters.provider_key.lower() in self._VECTOR_PROVIDERS:
                layer = QgsVectorLayer(*parameters.as_arguments())
            else:
                layer = QgsRasterLayer(*parameters.as_arguments())

            layer.setParent(None)
            layer.moveToThread(main_thread)
            if self.isCanceled():
                # Keep ownership until the GUI thread clears the result.
                self.layers[insertion_id] = layer
                return False

            if not layer.isValid():
                error = layer.error().summary()
                logger.warning(
                    f'Layer "{parameters.name}" is not valid: {error}'
                )

            if isinstance(parameters, QgisLayerCreationParameters):
                self._fix_crs(layer)
            self.layers[insertion_id] = layer

        return True

    def _create_vector_basemap(
        self,
        insertion_id: BatchLayerId,
        parameters: VectorBasemapCreationParameters,
    ) -> Optional[QgsMapLayer]:
        """Create a vector basemap and record its import diagnostics.

        :param insertion_id: Key used to link the layer to its import context.
        :param parameters: Basemap name, style URL and optional zoom limits.
        :return: The created layer, or ``None`` if creation failed.
        """
        try:
            layer, first_source = create_vector_basemap(
                parameters.name,
                parameters.style_url,
                parameters.z_min,
                parameters.z_max,
            )
        except Exception as error:
            # Do not keep a partially created worker-thread layer alive
            # through the traceback after the task finishes.
            self.result.errors[insertion_id] = error.with_traceback(None)
            return None

        if first_source is not None:
            self.result.partial_basemaps[insertion_id] = first_source
        return layer

    @staticmethod
    def _fix_crs(layer: QgsMapLayer) -> None:
        """Apply provider-specific CRS compatibility corrections."""
        provider = layer.dataProvider().name()
        if provider == "wms":
            provider_metadata = (
                QgsProviderRegistry.instance().providerMetadata("wms")
            )
            if provider_metadata is None:
                return

            parameters = provider_metadata.decodeUri(layer.source())
            crs_id = parameters.get("crs")
            if crs_id is None:
                return

            crs = QgsCoordinateReferenceSystem.fromOgcWmsCrs(crs_id)
            if crs.isValid():
                layer.setCrs(crs)
            return

        if (
            provider == "ogr"
            and not layer.crs().isValid()
            and is_ngw_container(layer)
        ):
            layer.setCrs(QgsCoordinateReferenceSystem.fromEpsgId(3857))


class QgisBatchLayerFactory:
    """Run a layer creation task and return its constructed layers."""

    def __init__(self, task_manager) -> None:
        self._task_manager = task_manager
        self._active_task: Optional[QgisLayerCreatorTask] = None

    def cancel(self) -> None:
        if self._active_task is not None:
            self._active_task.cancel()

    def create(
        self,
        parameters: Mapping[BatchLayerId, BatchLayerCreationParameters],
    ) -> QgisBatchLayerResult:
        task = QgisLayerCreatorTask(parameters)
        self._active_task = task
        event_loop = QEventLoop()
        task.taskCompleted.connect(event_loop.exit)
        task.taskTerminated.connect(event_loop.exit)
        self._task_manager.addTask(task)
        event_loop.exec()
        try:
            if task.isCanceled():
                task.layers.clear()
                return QgisBatchLayerResult()
            return task.result
        finally:
            self._active_task = None
