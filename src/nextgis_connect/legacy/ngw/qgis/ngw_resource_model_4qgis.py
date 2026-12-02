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

import os
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, cast
from urllib.parse import parse_qsl

from osgeo import ogr

from nextgis_connect.features.qml_processing import (
    QmlProcessor,
    qml_handlers_for_layer,
)
from nextgis_connect.legacy.ngw.core.ngw_base_map import (
    NGWBaseMap,
    NGWBaseMapExtSettings,
)
from nextgis_connect.legacy.ngw.core.ngw_feature import NGWFeature
from nextgis_connect.legacy.ngw.core.ngw_group_resource import NGWGroupResource
from nextgis_connect.legacy.ngw.core.ngw_point_cloud_layer import (
    NGWPointCloudLayer,
)
from nextgis_connect.legacy.ngw.core.ngw_qgis_style import (
    NGWQGISStyle,
    NGWQGISVectorStyle,
)
from nextgis_connect.legacy.ngw.core.ngw_raster_layer import NGWRasterLayer
from nextgis_connect.legacy.ngw.core.ngw_resource import NGWResource
from nextgis_connect.legacy.ngw.core.ngw_resource_creator import (
    ResourceCreator,
)
from nextgis_connect.legacy.ngw.core.ngw_resource_factory import (
    NGWResourceFactory,
)
from nextgis_connect.legacy.ngw.core.ngw_tileset import NGWTileset
from nextgis_connect.legacy.ngw.core.ngw_vector_layer import NGWVectorLayer
from nextgis_connect.legacy.ngw.core.ngw_webmap import (
    NGWWebMap,
    NGWWebMapGroup,
    NGWWebMapItem,
    NGWWebMapLayer,
    NGWWebMapRoot,
    WebMapBaseMap,
)
from nextgis_connect.legacy.ngw.core.ngw_wms_connection import NGWWmsConnection
from nextgis_connect.legacy.ngw.core.ngw_wms_layer import NGWWmsLayer
from nextgis_connect.legacy.ngw.core.ngw_wms_service import NGWWmsService
from nextgis_connect.legacy.ngw.qgis.point_cloud_upload_preparer import (
    CopcConversion,
    PointCloudUploadPreparer,
    PreparedPointCloudFile,
)
from nextgis_connect.legacy.ngw.qgis.qgis_ngw_connection import (
    NgwServerFeature,
    QgsNgwConnection,
)
from nextgis_connect.legacy.ngw.qgis.raster_upload_preparer import (
    RasterUploadPreparer,
)
from nextgis_connect.legacy.ngw.qt.qt_ngw_resource_model_job import (
    NGWResourceModelJob,
)
from nextgis_connect.legacy.ngw.qt.qt_ngw_resource_model_job_error import (
    JobError,
    JobWarning,
)
from nextgis_connect.legacy.ngw.resources.ngw_data_type import NgwDataType
from nextgis_connect.legacy.ngw.resources.ngw_field import NgwField
from nextgis_connect.legacy.settings.ng_connect_settings import (
    NgConnectSettings,
)
from nextgis_connect.platform.logging import logger
from nextgis_connect.platform.qgis.compat import (
    QGIS_3_42,
    FieldType,
    GeometryType,
    LayerType,
    WkbType,
)
from nextgis_connect.platform.qgis.errors import (
    ErrorCode,
    NgConnectError,
    NgwError,
)
from nextgis_connect.platform.qgis.extent_calculator import ExtentCalculator
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsFeedback,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsLayerTree,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsLayerTreeNode,
    QgsMapLayer,
    QgsPluginLayer,
    QgsPointCloudLayer,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterBlockFeedback,
    QgsRasterLayer,
    QgsValueRelationFieldFormatter,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgisInterface, QgsFileWidget
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QFile,
    QMimeDatabase,
    QUrl,
    QVariant,
)

from .compat_qgis import CompatQt

DEFAULT_QGIS_STYLES_DIR = (
    Path(__file__).parents[2] / "assets" / "styles" / "default"
)


def getQgsMapLayerEPSG(qgs_map_layer):
    crs = qgs_map_layer.crs().authid()
    if crs.find("EPSG:") >= 0:
        return int(crs.split(":")[1])
    return None


def yOriginTopFromQgisTmsUrl(qgs_tms_url):
    return qgs_tms_url.find("{-y}")


def get_wkt(qgis_geometry: QgsGeometry):
    wkt = qgis_geometry.asWkt()

    # if qgis_geometry.wkbType() < 0: # TODO: why this check was made?
    wkb_type = qgis_geometry.wkbType()
    wkt_fixes = {
        WkbType.PointZ: ("PointZ", "Point Z"),
        WkbType.LineString25D: ("LineStringZ", "LineString Z"),
        WkbType.Polygon25D: ("PolygonZ", "Polygon Z"),
        WkbType.MultiPoint25D: ("MultiPointZ", "MultiPoint Z"),
        WkbType.MultiLineString25D: (
            "MultiLineStringZ",
            "MultiLineString Z",
        ),
        WkbType.MultiPolygon25D: (
            "MultiPolygonZ",
            "MultiPolygon Z",
        ),
    }

    if wkb_type in wkt_fixes:
        wkt = wkt.replace(*wkt_fixes[wkb_type])

    return wkt


def get_real_wkb_type(qgs_vector_layer: QgsVectorLayer) -> WkbType:
    if Qgis.versionInt() >= QGIS_3_42:
        return qgs_vector_layer.wkbType()

    MAPINFO_DRIVER = "MapInfo File"
    if qgs_vector_layer.storageType() != MAPINFO_DRIVER:
        return qgs_vector_layer.wkbType()

    layer_path = qgs_vector_layer.source().split("|")[0]
    driver: ogr.Driver = ogr.GetDriverByName(MAPINFO_DRIVER)
    datasource: Optional[ogr.DataSource] = driver.Open(layer_path)
    assert datasource is not None
    layer: Optional[ogr.Layer] = datasource.GetLayer()
    assert layer is not None

    wkb_type: int = layer.GetGeomType()
    wkb_type_2d: int = (wkb_type & ~ogr.wkb25DBit) % 1000

    is_multi = False
    has_z = False

    for feature in layer:
        geometry: Optional[ogr.Geometry] = feature.GetGeometryRef()
        if geometry is None:
            continue

        feature_wkb_type = geometry.GetGeometryType()
        feature_wkb_type_2d = (feature_wkb_type & ~ogr.wkb25DBit) % 1000
        is_multi = is_multi or wkb_type_2d + 3 == feature_wkb_type_2d
        has_z = has_z or bool(feature_wkb_type & ogr.wkb25DBit)

        if is_multi and has_z:
            break

    if is_multi:
        wkb_type += 3
    if has_z:
        wkb_type |= ogr.wkb25DBit

    return WkbType(wkb_type)


@dataclass(frozen=True)
class ValueRelation:
    layer_id: str
    key_field: str
    value_field: str
    filter_expression: str

    @staticmethod
    def from_config(config: Dict[str, Any]) -> "ValueRelation":
        filter_expression = config.get("FilterExpression")
        return ValueRelation(
            config["Layer"],
            config["Key"],
            config["Value"],
            filter_expression.strip() if filter_expression else "",
        )


class QGISResourceJob(NGWResourceModelJob):
    SUITABLE_LAYER = 0
    SUITABLE_LAYER_BAD_GEOMETRY = 1
    SUITABLE_LAYER_UNSUPPORTED = 2

    _value_relations: Set[ValueRelation]
    _lookup_tables_id: Dict[ValueRelation, int]
    _groups: Dict[QgsLayerTreeGroup, NGWGroupResource]

    def __init__(self, ngw_version: Optional[str] = None) -> None:
        """Initialize the resource job and its per-job upload state.

        :param ngw_version: NGW version string, if already available.
        :return: None.
        """
        super().__init__()

        self.ngw_version = ngw_version
        self._feedback = QgsRasterBlockFeedback()
        self._copc_conversion = CopcConversion()
        self._point_cloud_supported_connections: Set[str] = set()

        self._value_relations = set()
        self._lookup_tables_id = {}
        self._groups = {}

    def _layer_status(self, layer_name, status):
        self.statusChanged.emit(f""""{layer_name}" - {status}""")

    def wait_for_copc_conversion(self) -> None:
        """Drain an active COPC conversion before stopping the worker thread."""
        self._copc_conversion.wait_for_finished()

    def _raise_if_canceled(self) -> None:
        if self._feedback is None or not self._feedback.isCanceled():
            return

        raise NgConnectError("Request was canceled")

    def isSuitableLayer(self, qgs_map_layer: QgsMapLayer):
        layer_type = qgs_map_layer.type()
        if layer_type == LayerType.VectorTile:
            return self.SUITABLE_LAYER_UNSUPPORTED

        if (
            layer_type == LayerType.Vector
            and qgs_map_layer.geometryType() == GeometryType.Unknown
        ):
            return self.SUITABLE_LAYER_BAD_GEOMETRY

        return self.SUITABLE_LAYER

    def _is_mbtiles_layer(self, qgs_map_layer: QgsMapLayer) -> bool:
        return self._mbtiles_path(qgs_map_layer) is not None

    def _mbtiles_path(self, qgs_map_layer: QgsMapLayer) -> Optional[Path]:
        source = qgs_map_layer.source()
        if not isinstance(source, str):
            return None

        candidates = []
        provider_type = qgs_map_layer.providerType()
        if isinstance(provider_type, str) and len(provider_type) > 0:
            try:
                provider_metadata = (
                    QgsProviderRegistry.instance().providerMetadata(
                        provider_type
                    )
                )
                parameters = provider_metadata.decodeUri(source)
                for key in ("path", "file", "filename", "url"):
                    value = parameters.get(key)
                    if isinstance(value, str):
                        candidates.append(value)
            except Exception:
                logger.debug(
                    "Could not decode layer source for MBTiles detection",
                    exc_info=True,
                )

        candidates.extend(
            value
            for key, value in parse_qsl(source, keep_blank_values=True)
            if key in ("path", "file", "filename", "url")
        )
        candidates.append(source)

        for candidate in candidates:
            mbtiles_path = self._mbtiles_path_from_candidate(candidate)
            if mbtiles_path is not None:
                return mbtiles_path

        return None

    def _mbtiles_path_from_candidate(self, candidate: str) -> Optional[Path]:
        path_text = candidate.split("|", 1)[0].strip()
        if len(path_text) == 0:
            return None

        url = QUrl(path_text)
        if url.isLocalFile():
            path_text = url.toLocalFile()

        mbtiles_index = path_text.casefold().find(".mbtiles")
        if mbtiles_index < 0:
            return None

        return Path(path_text[: mbtiles_index + len(".mbtiles")])

    def _ensure_no_geometry_supported(
        self,
        qgs_vector_layer: QgsVectorLayer,
        connection: QgsNgwConnection,
        *,
        requires_versioning: bool = False,
    ) -> None:
        if qgs_vector_layer.geometryType() != GeometryType.Null:
            return

        required_feature = NgwServerFeature.NO_GEOMETRY_LAYERS
        if requires_versioning:
            required_feature = NgwServerFeature.NO_GEOMETRY_LAYER_VERSIONING

        if connection.has_support_for_feature(required_feature):
            return

        required_version = required_feature.required_version
        raise JobError(
            f'Layer "{qgs_vector_layer.name()}" without geometry '
            f"requires NextGIS Web {required_version} or newer"
        )

    def _ensure_point_cloud_supported(
        self, connection: QgsNgwConnection
    ) -> None:
        """Require point-cloud support on the destination server.

        Reuse a successful check for the same connection within this job.

        :param connection: Connection to the destination NGW server.
        :return: None. The method returns normally only if support is confirmed.
        :raises NgConnectError: If support is unavailable, the check fails,
            or the job is canceled.
        """
        self._raise_if_canceled()
        connection_id = connection.connection_id
        if connection_id in self._point_cloud_supported_connections:
            return

        supported = connection.has_support_for_feature(
            NgwServerFeature.POINT_CLOUD_LAYER, feedback=self._feedback
        )
        self._raise_if_canceled()
        if not supported:
            # fmt: off
            message = QCoreApplication.translate(
                "QGISResourceJob",
                "The destination Web GIS server does not support point cloud uploads."
            )
            # fmt: on
            raise NgConnectError(
                "NGW resource type point_cloud_layer is not registered",
                user_message=message,
            )

        self._point_cloud_supported_connections.add(connection_id)

    def importQGISMapLayer(self, qgs_map_layer, ngw_parent_resource):
        self._raise_if_canceled()
        if (
            self.isSuitableLayer(qgs_map_layer)
            == self.SUITABLE_LAYER_UNSUPPORTED
        ):
            return []

        ngw_parent_resource.update()
        self._raise_if_canceled()

        layer_type = qgs_map_layer.type()

        if layer_type == LayerType.Vector:
            return [
                self.importQgsVectorLayer(qgs_map_layer, ngw_parent_resource)
            ]

        if layer_type == LayerType.Raster:
            if self._is_mbtiles_layer(qgs_map_layer):
                return [
                    self.importQgsTilesetLayer(
                        cast(QgsRasterLayer, qgs_map_layer),
                        ngw_parent_resource,
                    )
                ]

            layer_data_provider = qgs_map_layer.dataProvider().name()

            if layer_data_provider == "wms":
                return self.importQgsWMSLayer(
                    qgs_map_layer, ngw_parent_resource
                )

            return [
                self.importQgsRasterLayer(qgs_map_layer, ngw_parent_resource)
            ]

        if layer_type == LayerType.PointCloud:
            return [
                self.importQgsPointCloudLayer(
                    cast(QgsPointCloudLayer, qgs_map_layer),
                    ngw_parent_resource,
                )
            ]

        elif layer_type == LayerType.Plugin:
            return self.importQgsPluginLayer(
                qgs_map_layer, ngw_parent_resource
            )

        return []

    def importQgsPluginLayer(self, qgs_plugin_layer, ngw_group):
        # Look for QMS plugin layer
        if (
            qgs_plugin_layer.pluginLayerType() == "PyTiledLayer"
            and hasattr(qgs_plugin_layer, "layerDef")
            and hasattr(qgs_plugin_layer.layerDef, "serviceUrl")
        ):
            logger.debug(
                f'↑ Uploading plugin layer "{qgs_plugin_layer.name()}"'
            )

            new_layer_name = self.unique_resource_name(
                qgs_plugin_layer.name(), ngw_group
            )

            epsg = getattr(qgs_plugin_layer.layerDef, "epsg_crs_id", None)
            if epsg is None:
                epsg = getQgsMapLayerEPSG(qgs_plugin_layer)

            basemap_ext_settings = NGWBaseMapExtSettings(
                getattr(qgs_plugin_layer.layerDef, "serviceUrl", None),
                epsg,
                getattr(qgs_plugin_layer.layerDef, "zmin", None),
                getattr(qgs_plugin_layer.layerDef, "zmax", None),
                getattr(qgs_plugin_layer.layerDef, "yOriginTop", None),
            )

            ngw_basemap = NGWBaseMap.create_in_group(
                new_layer_name,
                ngw_group,
                qgs_plugin_layer.layerDef.serviceUrl,
                basemap_ext_settings,
                use_basemap_qms_object=(
                    ngw_group.res_factory.connection.has_support_for_feature(
                        NgwServerFeature.BASEMAP_QMS_OBJECT
                    )
                ),
            )

            return [ngw_basemap]

        return []

    def importQgsWMSLayer(self, qgs_wms_layer, ngw_group):
        logger.debug(f'↑ Uploading WMS layer "{qgs_wms_layer.name()}"')

        self._layer_status(
            qgs_wms_layer.name(),
            QgsApplication.translate(
                "QGISResourceJob", "create WMS connection"
            ),
        )

        layer_source = qgs_wms_layer.source()
        provider_metadata = QgsProviderRegistry.instance().providerMetadata(
            "wms"
        )
        parameters = provider_metadata.decodeUri(layer_source)

        if parameters.get("type", "") == "xyz":
            epsg = getQgsMapLayerEPSG(qgs_wms_layer)

            basemap_ext_settings = NGWBaseMapExtSettings(
                parameters.get("url"),
                epsg,
                parameters.get("zmin"),
                parameters.get("zmax"),
                yOriginTopFromQgisTmsUrl(parameters.get("url", "")),
            )

            ngw_basemap_name = self.unique_resource_name(
                qgs_wms_layer.name(), ngw_group
            )
            ngw_basemap = NGWBaseMap.create_in_group(
                ngw_basemap_name,
                ngw_group,
                parameters.get("url", ""),
                basemap_ext_settings,
                use_basemap_qms_object=(
                    ngw_group.res_factory.connection.has_support_for_feature(
                        NgwServerFeature.BASEMAP_QMS_OBJECT
                    )
                ),
            )
            return [ngw_basemap]
        else:
            ngw_wms_connection_name = self.unique_resource_name(
                qgs_wms_layer.name(), ngw_group
            )
            wms_connection = NGWWmsConnection.create_in_group(
                ngw_wms_connection_name,
                ngw_group,
                parameters.get("url", ""),
                parameters.get("version", "1.1.1"),
                (parameters.get("username"), parameters.get("password")),
            )

            self._layer_status(
                qgs_wms_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "creating WMS layer"
                ),
            )

            ngw_wms_layer_name = self.unique_resource_name(
                wms_connection.display_name + "_layer", ngw_group
            )

            layer_ids = parameters.get("layers", wms_connection.layers)
            if not isinstance(layer_ids, list):
                layer_ids = [layer_ids]

            wms_layer = NGWWmsLayer.create_in_group(
                ngw_wms_layer_name,
                ngw_group,
                wms_connection.resource_id,
                layer_ids,
                parameters.get("format"),
            )
            return [wms_connection, wms_layer]

    def importQgsTilesetLayer(
        self,
        qgs_raster_layer: QgsRasterLayer,
        ngw_parent_resource: NGWGroupResource,
    ) -> NGWTileset:
        self._raise_if_canceled()
        mbtiles_path = self._mbtiles_path(qgs_raster_layer)
        if mbtiles_path is None:
            raise JobError(
                f"Raster layer '{qgs_raster_layer.name()}' is not an "
                "MBTiles layer"
            )

        new_layer_name = self.unique_resource_name(
            qgs_raster_layer.name(),
            ngw_parent_resource,
        )
        logger.debug(
            f'↑ Uploading tileset "{qgs_raster_layer.name()}" '
            f'(with the name "{new_layer_name}")'
        )

        def uploadFileCallback(total_size, readed_size, value=None):
            if value is None:
                value = round(readed_size * 100 / total_size)
            self._layer_status(
                qgs_raster_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(value),
            )

        def createLayerCallback():
            self._layer_status(
                qgs_raster_layer.name(),
                QgsApplication.translate("QGISResourceJob", "creating"),
            )

        ngw_tileset = ResourceCreator.create_tileset(
            ngw_parent_resource,
            str(mbtiles_path),
            new_layer_name,
            uploadFileCallback,
            createLayerCallback,
            metadata=ResourceCreator.resource_creation_metadata(
                qgs_raster_layer
            ),
            feedback=self._feedback,
        )
        self._raise_if_canceled()

        logger.debug(
            f'↑ Tileset "{qgs_raster_layer.name()}" was uploaded with id '
            f"{ngw_tileset.resource_id}"
        )

        return ngw_tileset

    def importQgsRasterLayer(self, qgs_raster_layer, ngw_parent_resource):
        self._raise_if_canceled()
        if self._is_mbtiles_layer(qgs_raster_layer):
            raise JobError(
                f"Raster layer '{qgs_raster_layer.name()}' is not supported "
                "for upload"
            )

        if (
            self.isSuitableLayer(qgs_raster_layer)
            == self.SUITABLE_LAYER_UNSUPPORTED
        ):
            raise JobError(
                f"Raster layer '{qgs_raster_layer.name()}' is not supported "
                "for upload"
            )

        new_layer_name = self.unique_resource_name(
            qgs_raster_layer.name(), ngw_parent_resource
        )
        logger.debug(
            f'↑ Uploading raster layer "{qgs_raster_layer.name()}" (with the name "{new_layer_name}")'
        )

        def uploadFileCallback(total_size, readed_size, value=None):
            if value is None:
                value = round(readed_size * 100 / total_size)
            self._layer_status(
                qgs_raster_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(value),
            )

        def createLayerCallback():
            self._layer_status(
                qgs_raster_layer.name(),
                QgsApplication.translate("QGISResourceJob", "creating"),
            )

        is_converted, filepath = self.prepareImportRasterFile(qgs_raster_layer)

        ngw_raster_layer = ResourceCreator.create_raster_layer(
            ngw_parent_resource,
            filepath,
            new_layer_name,
            True,
            uploadFileCallback,
            createLayerCallback,
            metadata=ResourceCreator.resource_creation_metadata(
                qgs_raster_layer
            ),
            feedback=self._feedback,
        )
        self._raise_if_canceled()

        logger.debug(
            f'↑ Raster layer "{qgs_raster_layer.name()}" was uploaded with id {ngw_raster_layer.resource_id}'
        )

        if is_converted:
            os.remove(filepath)

        return ngw_raster_layer

    def importQgsPointCloudLayer(
        self,
        qgs_point_cloud_layer: QgsPointCloudLayer,
        ngw_parent_resource: NGWGroupResource,
    ) -> NGWPointCloudLayer:
        """Create an NGW resource from a QGIS point-cloud layer.

        Check the destination server before preparing the COPC file.

        :param qgs_point_cloud_layer: Layer to prepare and upload. Its assigned
            CRS is used only if the prepared COPC has no CRS.
        :param ngw_parent_resource: Destination NGW resource group.
        :return: Newly created NGW point-cloud layer.
        :raises DataPreparationError: If the source cannot be prepared or no
            unique NGW SRS can be resolved.
        :raises NgConnectError: If the server does not support point clouds,
            the upload fails, or the job is canceled.
        """
        self._ensure_point_cloud_supported(
            ngw_parent_resource.res_factory.connection
        )
        new_layer_name = self.unique_resource_name(
            qgs_point_cloud_layer.name(), ngw_parent_resource
        )
        logger.debug(
            '↑ Uploading point-cloud layer "%s" (with the name "%s")',
            qgs_point_cloud_layer.name(),
            new_layer_name,
        )

        def upload_file_callback(
            total_size: int,
            readed_size: int,
            value: Optional[int] = None,
        ) -> None:
            percent = (
                int(readed_size * 100 / total_size) if value is None else value
            )
            self._layer_status(
                qgs_point_cloud_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(percent),
            )

        def create_layer_callback() -> None:
            self._layer_status(
                qgs_point_cloud_layer.name(),
                QgsApplication.translate("QGISResourceJob", "creating"),
            )

        prepared_file = self.prepareImportPointCloudFile(qgs_point_cloud_layer)
        try:
            self._raise_if_canceled()
            ngw_point_cloud_layer = ResourceCreator.create_point_cloud_layer(
                ngw_parent_resource,
                str(prepared_file.upload_path),
                new_layer_name,
                qgs_point_cloud_layer.crs(),
                upload_file_callback,
                create_layer_callback,
                metadata=ResourceCreator.resource_creation_metadata(
                    qgs_point_cloud_layer
                ),
                feedback=self._feedback,
            )
            self._raise_if_canceled()
        finally:
            prepared_file.cleanup()

        self._layer_status(
            qgs_point_cloud_layer.name(),
            QgsApplication.translate("QGISResourceJob", "finishing"),
        )
        logger.debug(
            "↑ Point-cloud layer %s was uploaded with id %s",
            qgs_point_cloud_layer.name(),
            ngw_point_cloud_layer.resource_id,
        )
        return ngw_point_cloud_layer

    def importQgsVectorLayer(
        self,
        qgs_vector_layer: QgsVectorLayer,
        ngw_parent_resource: NGWGroupResource,
    ) -> Optional[NGWVectorLayer]:
        self._raise_if_canceled()
        if (
            self.isSuitableLayer(qgs_vector_layer)
            == self.SUITABLE_LAYER_UNSUPPORTED
        ):
            self.errorOccurred.emit(
                JobError(
                    f"Vector layer '{qgs_vector_layer.name()}' is not "
                    "supported for upload"
                )
            )
            return None

        self._ensure_no_geometry_supported(
            qgs_vector_layer,
            ngw_parent_resource.connection,
        )

        new_layer_name = self.unique_resource_name(
            qgs_vector_layer.name(), ngw_parent_resource
        )
        logger.debug(
            f'↑ Uploading vector layer "{qgs_vector_layer.name()}" (with the name "{new_layer_name}")'
        )

        def uploadFileCallback(total_size, readed_size, value=None):
            self._layer_status(
                qgs_vector_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(
                    int(
                        readed_size * 100 / total_size
                        if value is None
                        else value
                    )
                ),
            )

        def createLayerCallback():
            self._layer_status(
                qgs_vector_layer.name(),
                QgsApplication.translate("QGISResourceJob", "creating"),
            )

        if (
            self.isSuitableLayer(qgs_vector_layer)
            == self.SUITABLE_LAYER_BAD_GEOMETRY
        ):
            self.errorOccurred.emit(
                JobError(
                    f"Vector layer '{qgs_vector_layer.name()}' has no suitable geometry"
                )
            )
            return None

        filepath, old_fid_name, _ = self.prepareImportVectorFile(
            qgs_vector_layer
        )
        if filepath is None:
            self.errorOccurred.emit(
                JobError(
                    f"Can't prepare layer '{qgs_vector_layer.name()}'. Skipped!"
                )
            )
            return None

        ngw_vector_layer = ResourceCreator.create_vector_layer(
            ngw_parent_resource,
            filepath,
            new_layer_name,
            old_fid_name,
            uploadFileCallback,
            createLayerCallback,
            metadata=ResourceCreator.resource_creation_metadata(
                qgs_vector_layer
            ),
            feedback=self._feedback,
        )
        self._raise_if_canceled()

        fields_aliases: Dict[str, Dict[str, str]] = {}
        fields_datatypes: Dict[str, Dict[str, str]] = {}
        fields_lookup_table: Dict[str, Dict[str, Dict[str, Any]]] = {}
        fields_required: Dict[str, Dict[str, bool]] = {}
        for field in qgs_vector_layer.fields():
            alias = field.alias()
            lookup_table = None
            is_json_field = NgwField.is_qgs_field_json(field)
            is_required_field = NgwField.is_qgs_field_required(
                field, layer=qgs_vector_layer
            )
            editor_widget_setup = field.editorWidgetSetup()
            if editor_widget_setup.type() == "ValueRelation":
                config = editor_widget_setup.config().copy()
                related_layer = QgsValueRelationFieldFormatter.resolveLayer(
                    config, QgsProject.instance()
                )
                if related_layer is None:
                    continue

                config["Layer"] = related_layer.id()
                value_relation = ValueRelation.from_config(config)
                lookup_table = self._lookup_tables_id[value_relation]

            if (
                len(alias) == 0
                and lookup_table is None
                and not is_json_field
                and not is_required_field
            ):
                continue

            field_name = field.name()

            if len(alias) > 0:
                fields_aliases[field_name] = dict(display_name=alias)
            if is_json_field:
                fields_datatypes[field_name] = dict(datatype="JSON")
            if lookup_table is not None:
                fields_lookup_table[field_name] = dict(
                    lookup_table=dict(id=lookup_table)
                )
            if is_required_field:
                fields_required[field_name] = dict(required=True)

        if len(fields_aliases) > 0:
            self._layer_status(
                qgs_vector_layer.name(),
                QgsApplication.translate("QGISResourceJob", "adding aliases"),
            )

            try:
                ngw_vector_layer.update_fields_params(fields_aliases)
            except Exception as error:
                self.warningOccurred.emit(error)

        if len(fields_lookup_table) > 0:
            self._layer_status(
                qgs_vector_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "adding lookup tables"
                ),
            )
            try:
                ngw_vector_layer.update_fields_params(fields_lookup_table)
            except Exception as error:
                self.warningOccurred.emit(error)

        if len(
            fields_datatypes
        ) > 0 and ngw_parent_resource.connection.has_support_for_feature(
            NgwServerFeature.JSON_TYPE
        ):
            try:
                ngw_vector_layer.update_fields_params(fields_datatypes)
            except Exception as error:
                self.warningOccurred.emit(error)

        if len(
            fields_required
        ) > 0 and ngw_parent_resource.connection.has_support_for_feature(
            NgwServerFeature.REQUIRED_FIELDS
        ):
            try:
                ngw_vector_layer.update_fields_params(fields_required)
            except Exception as error:
                self.warningOccurred.emit(error)

        self._layer_status(
            qgs_vector_layer.name(),
            QgsApplication.translate("QGISResourceJob", "finishing"),
        )
        os.remove(filepath)

        return ngw_vector_layer

    def prepareImportVectorFile(self, qgs_vector_layer):
        self._layer_status(
            qgs_vector_layer.name(),
            QgsApplication.translate("QGISResourceJob", "preparing"),
        )

        gpkg_path, old_fid_name = self.prepareAsGPKG(qgs_vector_layer)
        return gpkg_path, old_fid_name, qgs_vector_layer

    def prepareImportRasterFile(
        self, qgs_raster_layer: QgsRasterLayer
    ) -> Tuple[bool, str]:
        self._layer_status(
            qgs_raster_layer.name(),
            QgsApplication.translate("QGISResourceJob", "preparing"),
        )

        preparer = RasterUploadPreparer(feedback=self._feedback)
        prepared_file = preparer.prepare(qgs_raster_layer)

        logger.debug(
            "Raster layer %s prepared for upload: %s",
            qgs_raster_layer.name(),
            prepared_file.upload_path,
        )

        return prepared_file.is_temporary, str(prepared_file.upload_path)

    def prepareImportPointCloudFile(
        self,
        qgs_point_cloud_layer: QgsPointCloudLayer,
    ) -> PreparedPointCloudFile:
        """Prepare a QGIS point-cloud layer for NGW upload.

        :param qgs_point_cloud_layer: Layer to convert or download as COPC.
        :return: Prepared COPC payload and cleanup ownership.
        """
        layer_name = qgs_point_cloud_layer.name()
        self._layer_status(
            layer_name,
            QgsApplication.translate("QGISResourceJob", "preparing"),
        )

        def on_download_progress(percent: int) -> None:
            self._layer_status(
                layer_name,
                QgsApplication.translate(
                    "QGISResourceJob", "downloading ({}%)"
                ).format(percent),
            )

        def on_conversion_progress(percent: Optional[int]) -> None:
            if percent is None:
                status = QgsApplication.translate(
                    "QGISResourceJob", "converting to COPC"
                )
            else:
                status = QgsApplication.translate(
                    "QGISResourceJob", "converting to COPC ({}%)"
                ).format(percent)
            self._layer_status(layer_name, status)

        return PointCloudUploadPreparer(
            feedback=self._feedback,
            download_progress_callback=on_download_progress,
            conversion=self._copc_conversion,
            conversion_progress_callback=on_conversion_progress,
        ).prepare(qgs_point_cloud_layer)

    def checkGeometry(self, qgs_vector_layer):
        has_simple_geometries = False
        has_multipart_geometries = False

        fids_with_not_valid_geom = []

        features_count = qgs_vector_layer.featureCount()
        progress = 0
        for features_counter, feature in enumerate(
            qgs_vector_layer.getFeatures(), start=1
        ):
            v = round(features_counter * 100 / features_count)
            if progress < v:
                progress = v
                self._layer_status(
                    qgs_vector_layer.name(),
                    QgsApplication.translate(
                        "QGISResourceJob", "checking geometry ({}%)"
                    ).format(progress),
                )

            fid, geom = feature.geometry(), feature.id()

            if geom is None:
                fids_with_not_valid_geom.append(fid)
                continue

            # Fix one point line. Method isGeosValid return true for same geometry.
            if geom.type() == GeometryType.Line:
                if geom.isMultipart():
                    for polyline in geom.asMultiPolyline():
                        if len(polyline) < 2:
                            fids_with_not_valid_geom.append(fid)
                            break
                elif len(geom.asPolyline()) < 2:
                    fids_with_not_valid_geom.append(fid)

            elif geom.type() == GeometryType.Polygon:
                if geom.isMultipart():
                    for polygon in geom.asMultiPolygon():
                        for polyline in polygon:
                            if len(polyline) < 4:
                                logger.warning(
                                    f"Feature {fid} has not valid geometry (less then 4 points)"
                                )
                                fids_with_not_valid_geom.append(fid)
                                break
                else:
                    for polyline in geom.asPolygon():
                        if len(polyline) < 4:
                            logger.warning(
                                f"Feature {fid} has not valid geometry (less then 4 points)"
                            )
                            fids_with_not_valid_geom.append(fid)
                            break

            if geom.isMultipart():
                has_multipart_geometries = True
            else:
                has_simple_geometries = True

            # Do not validate geometries (rely on NGW):
            # errors = feature.geometry().validateGeometry()
            # if len(errors) != 0:
            #     log("Feature %s has invalid geometry: %s" % (str(feature.id()), ', '.join(err.what() for err in errors)))
            #     fids_with_not_valid_geom.append(feature.id())

        return (
            has_multipart_geometries and has_simple_geometries,
            fids_with_not_valid_geom,
        )

    def createLayer4Upload(
        self,
        qgs_vector_layer_src,
        fids_with_notvalid_geom,
        has_mixed_geoms,
    ):
        geometry_type = self.determineGeometry4MemoryLayer(
            qgs_vector_layer_src, has_mixed_geoms
        )

        import_crs = QgsCoordinateReferenceSystem.fromEpsgId(4326)
        qgs_vector_layer_dst = QgsVectorLayer(
            f"{geometry_type}?crs={import_crs.authid()}",
            "temp",
            "memory",
        )

        qgs_vector_layer_dst.startEditing()

        for field in qgs_vector_layer_src.fields():
            qgs_vector_layer_dst.addAttribute(field)

        qgs_vector_layer_dst.commitChanges()
        qgs_vector_layer_dst.startEditing()
        features_count = qgs_vector_layer_src.featureCount()

        progress = 0
        for features_counter, feature in enumerate(
            qgs_vector_layer_src.getFeatures(), start=1
        ):
            if feature.id() in fids_with_notvalid_geom:
                continue

            # Additional checks for geom correctness.
            # TODO: this was done in self.checkGeometry() but we've remove using of this method. Maybe return using this method back.
            if feature.geometry().isNull():
                logger.warning(f"Skip feature {feature.id()}: empty geometry")
                continue

            new_geometry: QgsGeometry = feature.geometry()
            new_geometry.get().convertTo(
                QgsWkbTypes.dropZ(new_geometry.wkbType())
            )
            new_geometry.transform(
                QgsCoordinateTransform(
                    qgs_vector_layer_src.crs(),
                    import_crs,
                    QgsProject.instance(),
                )
            )
            if has_mixed_geoms:
                new_geometry.convertToMultiType()

            # Add field values one by one. While in QGIS 2 we can just addFeature() regardless of field names, in QGIS 3 we must strictly
            # define field names where the values are copied to.
            new_feature = QgsFeature(qgs_vector_layer_dst.fields())
            new_feature.setGeometry(new_geometry)
            for field in qgs_vector_layer_src.fields():
                fname = field.name()
                fval = feature[field.name()]
                new_feature.setAttribute(fname, fval)
            qgs_vector_layer_dst.addFeature(new_feature)

            v = round(features_counter * 100 / features_count)
            if progress < v:
                progress = v
                self._layer_status(
                    qgs_vector_layer_src.name(),
                    QgsApplication.translate(
                        "QGISResourceJob", "preparing layer ({}%)"
                    ).format(progress),
                )

        qgs_vector_layer_dst.commitChanges()

        if len(fids_with_notvalid_geom) != 0:
            # fmt: off
            msg = QCoreApplication.translate(
                "QGISResourceJob",
                "We've excluded features with id {0} for layer '{1}'. Reason: invalid geometry."
            ).format(
                "["
                + ", ".join(str(fid) for fid in fids_with_notvalid_geom)
                + "]",
                qgs_vector_layer_src.name(),
            )
            # fmt: on

            self.warningOccurred.emit(JobWarning(msg))

        return qgs_vector_layer_dst

    def determineGeometry4MemoryLayer(self, qgs_vector_layer, has_mixed_geoms):
        geometry_type = None
        if qgs_vector_layer.geometryType() == GeometryType.Point:
            geometry_type = "point"
        elif qgs_vector_layer.geometryType() == GeometryType.Line:
            geometry_type = "linestring"
        elif qgs_vector_layer.geometryType() == GeometryType.Polygon:
            geometry_type = "polygon"
        else:
            raise NgConnectError("Unsupported geometry")

        # if has_multipart_geometries:
        if has_mixed_geoms:
            geometry_type = "multi" + geometry_type
        else:
            for feature in qgs_vector_layer.getFeatures():
                g = feature.geometry()
                if g.isNull():
                    continue  # cannot detect geom type because of empty geom
                if g.isMultipart():
                    geometry_type = "multi" + geometry_type
                break

        return geometry_type

    def prepareAsGPKG(
        self, qgs_vector_layer: QgsVectorLayer
    ) -> Tuple[str, Optional[str]]:
        tmp_gpkg_fd, tmp_gpkg_path = tempfile.mkstemp(suffix=".gpkg")
        os.close(tmp_gpkg_fd)
        Path(tmp_gpkg_path).unlink(missing_ok=True)

        source_srs = qgs_vector_layer.sourceCrs()
        destination_srs = QgsCoordinateReferenceSystem.fromEpsgId(3857)

        project = QgsProject.instance()
        assert project is not None

        old_fid_name = None
        pk_attributes = qgs_vector_layer.primaryKeyAttributes()
        if len(pk_attributes) == 1:
            pk_field = qgs_vector_layer.fields().at(pk_attributes[0])
            if pk_field.type() in (
                NgwDataType.INTEGER.qt_value,
                NgwDataType.BIGINT.qt_value,
            ):
                old_fid_name = pk_field.name()

        fid_name = "0xFEEDC0DE"

        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        options.layerName = qgs_vector_layer.name()
        options.fileEncoding = "UTF-8"
        options.layerOptions = [
            *QgsVectorFileWriter.defaultDatasetOptions("GPKG"),
            f"FID={fid_name}",
            "SPATIAL_INDEX=NO",
        ]

        fields = QgsFields()
        fields.append(QgsField(fid_name, FieldType.LongLong))
        for field in qgs_vector_layer.fields().toList():
            fields.append(field)

        writer = QgsVectorFileWriter.create(
            fileName=tmp_gpkg_path,
            fields=fields,
            geometryType=get_real_wkb_type(qgs_vector_layer),
            transformContext=project.transformContext(),
            srs=destination_srs,
            options=options,
        )
        assert writer is not None

        transform = None
        if source_srs != destination_srs:
            transform = QgsCoordinateTransform(
                source_srs, destination_srs, QgsProject.instance()
            )

        for feature in cast(
            Iterable[QgsFeature], qgs_vector_layer.getFeatures()
        ):
            try:
                target_feature = QgsFeature(fields)
                geometry = feature.geometry()
                if transform is not None:
                    geometry.transform(transform)
                target_feature.setGeometry(geometry)

                target_feature.setAttributes([None, *feature.attributes()])

                writer.addFeature(target_feature)
            except Exception:
                # fmt: off
                self.warningOccurred.emit(
                    JobWarning(
                        QgsApplication.translate(
                            "QGISResourceJob",
                            "Feature {} haven't been added."
                            " Please check geometry"
                        ).format(feature.id())
                    )
                )
                # fmt: on
                continue

        del writer  # save changes

        return tmp_gpkg_path, old_fid_name

    def upload_qml_file(
        self, ngw_layer_resource, qml_filename, style_name=None
    ):
        def uploadFileCallback(total_size, readed_size):
            self.statusChanged.emit(
                QgsApplication.translate(
                    "QGISResourceJob", 'Style for "{}"'
                ).format(ngw_layer_resource.display_name)
                + " - "
                + QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(int(readed_size * 100 / total_size))
            )

        return ngw_layer_resource.create_qml_style(
            qml_filename, uploadFileCallback, style_name
        )

    def addStyle(
        self,
        ngw_layer_resource,
        qgs_map_layer,
        source_style_name,
        target_style_name=None,
    ) -> Optional[NGWQGISStyle]:
        if not isinstance(qgs_map_layer, (QgsVectorLayer, QgsRasterLayer)):
            return None
        if (
            isinstance(ngw_layer_resource, NGWVectorLayer)
            and ngw_layer_resource.geometry_type == GeometryType.Null
        ):
            return None

        style_manager = qgs_map_layer.styleManager()
        assert style_manager is not None

        with tempfile.NamedTemporaryFile(
            "w", suffix=".qml", delete=False
        ) as qml_file:
            temp_filename = qml_file.name
            qml_data = style_manager.style(source_style_name).xmlData()

            qml_data = self._process_qml_for_upload(qml_data, qgs_map_layer)

            qml_file.write(qml_data)

        if target_style_name is None:
            target_style_name = (
                None
                if style_manager.isDefault(source_style_name)
                else source_style_name
            )

        ngw_resource = self.upload_qml_file(
            ngw_layer_resource, temp_filename, target_style_name
        )
        os.remove(temp_filename)
        return ngw_resource

    def updateStyle(self, qgs_map_layer, ngw_layer_resource):
        if not isinstance(qgs_map_layer, (QgsVectorLayer, QgsRasterLayer)):
            return

        style_manager = qgs_map_layer.styleManager()
        assert style_manager is not None

        current_style = style_manager.currentStyle()

        with tempfile.NamedTemporaryFile(
            "w", suffix=".qml", delete=False
        ) as qml_file:
            temp_filename = qml_file.name
            qml_data = style_manager.style(current_style).xmlData()
            qml_data = self._process_qml_for_upload(qml_data, qgs_map_layer)
            qml_file.write(qml_data)

        self.updateQMLStyle(temp_filename, ngw_layer_resource)

        os.remove(temp_filename)

    @staticmethod
    def _process_qml_for_upload(qml_data, qgs_map_layer):
        settings = NgConnectSettings()
        handlers = qml_handlers_for_layer(
            qgs_map_layer,
            embed_svg_images=settings.embed_svg_images_in_qml,
            path_resolver=QgsProject.instance().pathResolver(),
        )
        return QmlProcessor(qml_data, handlers).process()

    def updateQMLStyle(self, qml, ngw_layer_resource):
        def uploadFileCallback(total_size, readed_size):
            self.statusChanged.emit(
                QgsApplication.translate(
                    "QGISResourceJob", 'Style for "{}"'
                ).format(ngw_layer_resource.display_name)
                + " - "
                + QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(int(readed_size * 100 / total_size))
            )

        ngw_layer_resource.update_qml(qml, uploadFileCallback)

    def getQMLDefaultStyle(self):
        gtype = self.ngw_layer._json[self.ngw_layer.type_id]["geometry_type"]

        if gtype in ["LINESTRING", "MULTILINESTRING"]:
            return str(DEFAULT_QGIS_STYLES_DIR / "line_style.qml")
        if gtype in ["POINT", "MULTIPOINT"]:
            return str(DEFAULT_QGIS_STYLES_DIR / "point_style.qml")
        if gtype in ["POLYGON", "MULTIPOLYGON"]:
            return str(DEFAULT_QGIS_STYLES_DIR / "polygon_style.qml")

        return None

    def _defStyleForVector(self, ngw_layer) -> Optional[NGWResource]:
        qml = self.getQMLDefaultStyle()

        if qml is None:
            self.errorOccurred.emit(
                "There is no defalut style description for create new style."
            )
            return None

        return self.upload_qml_file(ngw_layer, qml)

    def _defStyleForRaster(self, ngw_layer):
        return ngw_layer.create_style()

    def importAttachments(
        self, qgs_vector_layer: QgsVectorLayer, ngw_resource: NGWVectorLayer
    ):
        """Checks if the layer attributes have widgets
        of type "Attachment" and "Storage Type"
        matches "existing file" and then tries
        to import the attachment
        """
        self._raise_if_canceled()

        def uploadFileCallback(total_size, readed_size, value=None):
            self._layer_status(
                full_path,
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(
                    int(
                        readed_size * 100 / total_size
                        if value is None
                        else value
                    )
                ),
            )

        if ngw_resource.type_id != NGWVectorLayer.type_id:
            return

        ngw_ftrs = []
        for attrInx in qgs_vector_layer.attributeList():
            editor_widget = qgs_vector_layer.editorWidgetSetup(attrInx)
            if editor_widget.type() != "ExternalResource":
                continue

            editor_config = editor_widget.config()

            # storagetype can be str or null qvariant
            is_local = not editor_config["StorageType"]
            GET_FILE_MODE = QgsFileWidget.StorageMode.GetFile
            is_file = editor_config["StorageMode"] == GET_FILE_MODE
            if is_local and is_file:
                root_dir = ""

                if (
                    editor_config["RelativeStorage"]
                    == QgsFileWidget.RelativeStorage.RelativeProject
                ):
                    root_dir = QgsProject.instance().homePath()
                if (
                    editor_config["RelativeStorage"]
                    == QgsFileWidget.RelativeStorage.RelativeDefaultPath
                ):
                    root_dir = editor_config["DefaultRoot"]

                root_dir = (
                    Path(root_dir)
                    if root_dir is not None
                    and not isinstance(root_dir, QVariant)
                    else Path()
                )

                for finx, ftr in enumerate(
                    cast(Iterable[QgsFeature], qgs_vector_layer.getFeatures())
                ):
                    self._raise_if_canceled()

                    file_path = ftr.attributes()[attrInx]
                    if not isinstance(file_path, str):
                        continue

                    full_path = root_dir / file_path
                    if not full_path.is_file():
                        continue

                    if len(ngw_ftrs) == 0:
                        # Lazy loading
                        ngw_ftrs = ngw_resource.get_features()

                    logger.debug(f"Load file: {full_path}")
                    mime_type = (
                        QMimeDatabase()
                        .mimeTypeForFileNameAndData(
                            str(full_path), QFile(str(full_path))
                        )
                        .name()
                    )
                    if mime_type == "application/octet-stream":
                        mime_type = None
                    uploaded_file_info = ngw_ftrs[
                        finx
                    ].ngw_vector_layer.res_factory.connection.upload_file(
                        str(full_path),
                        uploadFileCallback,
                        mime_type=mime_type,
                        feedback=self._feedback,
                    )
                    self._raise_if_canceled()
                    logger.debug(f"Uploaded file info: {uploaded_file_info}")
                    ngw_ftrs[finx].link_attachment(
                        full_path.name, uploaded_file_info, mime_type
                    )

    def overwriteQGISMapLayer(self, qgs_map_layer, ngw_layer_resource):
        layer_type = qgs_map_layer.type()

        if layer_type == LayerType.Vector:
            return self.overwriteQgsVectorLayer(
                qgs_map_layer, ngw_layer_resource
            )

        return None

    def overwriteQgsVectorLayer(self, qgs_map_layer, ngw_layer_resource):
        block_size = 10
        total_count = qgs_map_layer.featureCount()

        self._layer_status(
            ngw_layer_resource.display_name,
            QgsApplication.translate(
                "QGISResourceJob", "removing all features"
            ),
        )
        ngw_layer_resource.delete_all_features()

        features_counter = 0
        progress = 0
        for features in self.getFeaturesPart(
            qgs_map_layer, ngw_layer_resource, block_size
        ):
            ngw_layer_resource.patch_features(features)

            features_counter += len(features)
            v = int(features_counter * 100 / total_count)
            if progress < v:
                progress = v
                self._layer_status(
                    ngw_layer_resource.display_name,
                    QgsApplication.translate(
                        "QGISResourceJob", "adding features ({}%)"
                    ).format(progress),
                )

    def getFeaturesPart(self, qgs_map_layer, ngw_layer_resource, pack_size):
        ngw_features = []
        for qgsFeature in qgs_map_layer.getFeatures():
            ngw_features.append(
                NGWFeature(
                    self.createNGWFeatureDictFromQGSFeature(
                        ngw_layer_resource, qgsFeature, qgs_map_layer
                    ),
                    ngw_layer_resource,
                )
            )

            if len(ngw_features) == pack_size:
                yield ngw_features
                ngw_features = []

        if len(ngw_features) > 0:
            yield ngw_features

    def createNGWFeatureDictFromQGSFeature(
        self, ngw_layer_resource, qgs_feature, qgs_map_layer
    ):
        feature_dict = {}

        # id need only for update not for create
        # feature_dict["id"] = qgs_feature.id() + 1 # Fix NGW behavior
        g = qgs_feature.geometry()
        g.transform(
            QgsCoordinateTransform(
                qgs_map_layer.crs(),
                QgsCoordinateReferenceSystem.fromEpsgId(
                    ngw_layer_resource.srs(),
                ),
                QgsProject.instance(),
            )
        )
        if ngw_layer_resource.is_geom_multy():
            g.convertToMultiType()
        feature_dict["geom"] = get_wkt(g)

        attributes = {}
        for qgsField in qgs_feature.fields().toList():
            value = qgs_feature.attribute(qgsField.name())
            attributes[qgsField.name()] = CompatQt.get_clean_python_value(
                value
            )

        feature_dict["fields"] = (
            ngw_layer_resource.construct_ngw_feature_as_json(attributes)
        )

        return feature_dict


class QGISResourcesUploader(QGISResourceJob):
    def __init__(
        self,
        qgs_layer_tree_nodes: List[QgsLayerTreeNode],
        parent_group_resource: NGWGroupResource,
        iface: QgisInterface,
        ngw_version=None,
    ):
        super().__init__(ngw_version)
        self.qgs_layer_tree_nodes = qgs_layer_tree_nodes
        self.parent_group_resource = parent_group_resource
        self.iface = iface
        self._layers_total = 0
        self._processed_layers = 0
        self._current_layer_number: Optional[int] = None

    def _do(self):
        self._raise_if_canceled()
        self._find_lookup_tables()
        self._raise_if_canceled()
        self._check_quote()
        self._raise_if_canceled()

        self._add_group_tree()
        self._raise_if_canceled()
        self._add_lookup_tables()
        self._raise_if_canceled()

        ngw_webmap_root_group = NGWWebMapRoot()
        ngw_webmap_basemaps = []
        self._initialize_layer_progress()
        self.process_one_level_of_layers_tree(
            self.qgs_layer_tree_nodes,
            self.parent_group_resource,
            ngw_webmap_root_group,
            ngw_webmap_basemaps,
        )
        self._raise_if_canceled()

        # The group was attached resources,  therefore, it is necessary to upgrade for get children flag
        self.parent_group_resource.update()
        self._raise_if_canceled()

    def _check_quote(self, add_map: bool = False) -> None:
        """Check point-cloud support and resource quotas before uploading.

        Skip the quota check if its endpoint returns HTTP 404.

        :param add_map: Whether to include a web map in the quota calculation.
        :return: None. The method returns normally if upload can proceed.
        :raises NgConnectError: If a check fails or the job is canceled.
        """

        def resource_type_for_layer(node: QgsLayerTreeNode) -> Optional[str]:
            """Determine which NGW resource type a layer would create.

            :param node: Layer node in the QGIS layer tree.
            :return: NGW resource type identifier, or None if the layer
                cannot be uploaded.
            """
            layer = cast(QgsLayerTreeLayer, node).layer()
            if (
                layer is None
                or self.isSuitableLayer(layer)
                == self.SUITABLE_LAYER_UNSUPPORTED
            ):
                return None

            if isinstance(layer, QgsVectorLayer):
                return "vector_layer"
            if isinstance(layer, QgsRasterLayer):
                if self._is_mbtiles_layer(layer):
                    return "tileset"

                data_provider = layer.dataProvider().name()  # type: ignore
                if data_provider == "wms":
                    registry = QgsProviderRegistry.instance()
                    provider_metadata = registry.providerMetadata("wms")
                    parameters = provider_metadata.decodeUri(layer.source())
                    return (
                        "basemap_layer"
                        if parameters.get("type") == "xyz"
                        else "wmsclient_layer"
                    )
                return "raster_layer"
            if isinstance(layer, QgsPointCloudLayer):
                return NGWPointCloudLayer.type_id
            if isinstance(layer, QgsPluginLayer):
                return "basemap_layer"
            return None

        def resource_type_for_node(
            node: QgsLayerTreeNode,
        ) -> List[Optional[str]]:
            if node.nodeType() == QgsLayerTreeNode.NodeType.NodeLayer:
                return [resource_type_for_layer(node)]

            layers_node: List[Optional[str]] = []
            for child in node.children():
                if child.nodeType() == QgsLayerTreeNode.NodeType.NodeLayer:
                    layers_node.append(resource_type_for_layer(child))
                else:
                    layers_node.extend(resource_type_for_node(child))
            return layers_node

        resources_type = []
        for node in self.qgs_layer_tree_nodes:
            resources_type.extend(resource_type_for_node(node))

        counter = Counter(resources_type)
        if len(self._value_relations) > 0:
            counter["lookup_table"] = len(self._value_relations)
        if add_map:
            counter["webmap"] = 1
        del counter[None]

        connection = self.parent_group_resource.res_factory.connection
        if NGWPointCloudLayer.type_id in counter:
            self._ensure_point_cloud_supported(connection)

        try:
            connection.post(
                "/api/component/resource/check_quota",
                counter,
                feedback=self._feedback,
            )
        except NgwError as error:
            if error.code == ErrorCode.NotFound:
                return

            raise NgwError(
                code=ErrorCode.QuotaExceeded,
                detail=error.log_message,
            ) from None

        except Exception as error:
            raise NgConnectError from error

    def _find_lookup_tables(self) -> None:
        def collect_value_relations(layer_node: QgsLayerTreeNode) -> None:
            layer_node = cast(QgsLayerTreeLayer, layer_node)
            layer = layer_node.layer()
            assert layer is not None
            if not isinstance(layer, QgsVectorLayer):
                return

            for attribute_index in layer.attributeList():
                editor_widget_setup = layer.editorWidgetSetup(attribute_index)
                if editor_widget_setup.type() != "ValueRelation":
                    continue

                config = editor_widget_setup.config().copy()
                related_layer = QgsValueRelationFieldFormatter.resolveLayer(
                    config, QgsProject.instance()
                )

                if related_layer is None:
                    related_layer_name = config.get("LayerName", "")
                    logger.warning(
                        f"Missing layer form dependency: layer '{layer.name()}' requires layer '{related_layer_name}'"
                    )
                    continue

                config["Layer"] = related_layer.id()
                self._value_relations.add(ValueRelation.from_config(config))

        for node in self.qgs_layer_tree_nodes:
            self._raise_if_canceled()

            if isinstance(node, QgsLayerTreeGroup):
                for layer_node in node.findLayers():
                    collect_value_relations(layer_node)
            elif isinstance(node, QgsLayerTreeLayer):
                collect_value_relations(node)

    def _initialize_layer_progress(self) -> None:
        self._layers_total = self._uploadable_layers_count(
            self.qgs_layer_tree_nodes
        )
        self._processed_layers = 0
        self._current_layer_number = None

    def _uploadable_layers_count(self, nodes: List[QgsLayerTreeNode]) -> int:
        count = 0
        for node in nodes:
            if isinstance(node, QgsLayerTreeLayer):
                layer = node.layer()
                if (
                    layer is not None
                    and self.isSuitableLayer(layer) == self.SUITABLE_LAYER
                ):
                    count += 1
            elif isinstance(node, QgsLayerTreeGroup):
                count += self._uploadable_layers_count(node.children())

        return count

    def _layer_status(self, layer_name, status):
        if self._current_layer_number is not None and self._layers_total > 1:
            status += f"\n({self._current_layer_number}/{self._layers_total})"

        super()._layer_status(layer_name, status)

    def process_one_level_of_layers_tree(
        self,
        qgs_layer_tree_nodes,
        ngw_resource_group,
        ngw_webmap_item,
        ngw_webmap_basemaps,
    ):
        self._raise_if_canceled()
        for node in qgs_layer_tree_nodes:
            self._raise_if_canceled()

            if isinstance(node, QgsLayerTreeLayer):
                if self.isSuitableLayer(node.layer()) != self.SUITABLE_LAYER:
                    continue
                layer = node.layer()
                assert layer is not None
                self._processed_layers += 1
                self._current_layer_number = self._processed_layers
                try:
                    self.add_layer(
                        ngw_resource_group,
                        node,
                        ngw_webmap_item,
                        ngw_webmap_basemaps,
                    )
                finally:
                    self._current_layer_number = None
            else:
                self.add_group(
                    ngw_resource_group,
                    node,
                    ngw_webmap_item,
                    ngw_webmap_basemaps,
                )

    def _add_group_tree(self) -> None:
        self.statusChanged.emit(
            QgsApplication.translate(
                "QGISResourceJob", "A group tree is being created"
            )
        )
        for node in self.qgs_layer_tree_nodes:
            self._raise_if_canceled()

            if not QgsLayerTree.isGroup(node):
                continue
            self.__add_group_level(
                self.parent_group_resource, cast(QgsLayerTreeGroup, node)
            )

    def __add_group_level(
        self,
        parent_group_resource: NGWGroupResource,
        group_node: QgsLayerTreeGroup,
    ) -> None:
        group_name = self.unique_resource_name(
            group_node.name(), parent_group_resource
        )

        child_group_resource = ResourceCreator.create_group(
            parent_group_resource,
            group_name,
            feedback=self._feedback,
        )
        self._raise_if_canceled()
        self.putAddedResourceToResult(child_group_resource)
        self._groups[group_node] = child_group_resource

        for node in group_node.children():
            self._raise_if_canceled()

            if not QgsLayerTree.isGroup(node):
                continue
            self.__add_group_level(
                child_group_resource, cast(QgsLayerTreeGroup, node)
            )

    def _add_lookup_tables(self) -> None:
        def extract_items(
            layer_node: QgsLayerTreeLayer, value_relation: ValueRelation
        ) -> Dict[str, str]:
            layer = layer_node.layer()
            assert layer is not None
            layer = cast(QgsVectorLayer, layer)
            request = QgsFeatureRequest()
            if len(value_relation.filter_expression) > 0:
                request.setFilterExpression(value_relation.filter_expression)
            result: Dict[str, str] = {}
            for feature in layer.getFeatures(request):  # type: ignore
                key = feature[value_relation.key_field]
                if key is None or isinstance(key, QVariant):
                    continue
                key = str(key)
                value = str(feature[value_relation.value_field])
                result[key] = value
            return result

        project = QgsProject.instance()
        assert project is not None
        root = project.layerTreeRoot()
        assert root is not None
        for value_relation in self._value_relations:
            self._raise_if_canceled()

            layer_node = root.findLayer(value_relation.layer_id)
            assert layer_node is not None

            parent_node = cast(
                Optional[QgsLayerTreeGroup], layer_node.parent()
            )
            parent_group_resource = self._groups.get(
                parent_node,
                self.parent_group_resource,  # type: ignore
            )

            lookup_table_name = self.unique_resource_name(
                layer_node.name(), parent_group_resource
            )
            layer = layer_node.layer()
            assert layer is not None
            layer = cast(QgsVectorLayer, layer)
            lookup_table = ResourceCreator.create_lookup_table(
                lookup_table_name,
                extract_items(layer_node, value_relation),
                parent_group_resource,
                metadata=ResourceCreator.resource_creation_metadata(layer),
            )
            self._lookup_tables_id[value_relation] = lookup_table.resource_id
            self.putAddedResourceToResult(lookup_table)

    def add_layer(
        self,
        ngw_resource_group: NGWGroupResource,
        layer_tree_item: QgsLayerTreeLayer,
        ngw_webmap_item: NGWWebMapItem,
        ngw_webmap_basemaps: List[WebMapBaseMap],
    ) -> None:
        """Upload a layer and record the resources that were created.

        In a batch, upload failures are reported through the warning signal
        so the remaining layers can be processed.

        :param ngw_resource_group: Destination group on the NGW server.
        :param layer_tree_item: Source layer node in the QGIS layer tree.
        :param ngw_webmap_item: Parent for any web map entries created.
        :param ngw_webmap_basemaps: List to which any created basemap is added.
        :return: None. Created resources are recorded in the job result.
        :raises Exception: If an upload fails for a single selected layer or
            the operation is canceled.
        """
        self._raise_if_canceled()
        try:
            ngw_resources = self.importQGISMapLayer(
                layer_tree_item.layer(), ngw_resource_group
            )
        except Exception as e:
            if self._feedback is not None and self._feedback.isCanceled():
                raise

            logger.exception("Exception during adding layer")

            has_several_elements = len(self.qgs_layer_tree_nodes) > 1
            group_selected = len(
                self.qgs_layer_tree_nodes
            ) == 1 and isinstance(
                self.qgs_layer_tree_nodes[0], QgsLayerTreeGroup
            )

            if has_several_elements or group_selected:
                layer = layer_tree_item.layer()
                if isinstance(layer, QgsPointCloudLayer) and isinstance(
                    e, NgConnectError
                ):
                    self.warningOccurred.emit(e)
                else:
                    self.warningOccurred.emit(
                        JobError(
                            f'Uploading layer "{layer.name()}" failed. Skipped.',
                            e,
                        )
                    )
                return
            else:
                raise e

        for ngw_resource in ngw_resources:
            self._raise_if_canceled()
            self.putAddedResourceToResult(ngw_resource)

            if ngw_resource.type_id in [
                NGWVectorLayer.type_id,
                NGWRasterLayer.type_id,
            ]:
                qgs_map_layer = layer_tree_item.layer()
                assert qgs_map_layer is not None
                style_manager = qgs_map_layer.styleManager()
                assert style_manager is not None
                current_style = style_manager.currentStyle()

                for style_name in style_manager.styles():
                    self._raise_if_canceled()

                    ngw_style = self.addStyle(
                        ngw_resource, qgs_map_layer, style_name
                    )
                    if ngw_style is None:
                        continue

                    self.putAddedResourceToResult(ngw_style)

                    if style_name == current_style:
                        ngw_webmap_item.appendChild(
                            NGWWebMapLayer(
                                ngw_style.resource_id,
                                layer_tree_item.layer().name(),
                                is_visible=layer_tree_item.itemVisibilityChecked(),
                                transparency=None,
                                legend=layer_tree_item.isExpanded(),
                            )
                        )

                # Add style to layer, therefore, it is necessary to upgrade layer resource for get children flag
                ngw_resource.update()

                # check and import attachments
                if ngw_resource.type_id == NGWVectorLayer.type_id:
                    self.importAttachments(
                        layer_tree_item.layer(), ngw_resource
                    )
                    self._raise_if_canceled()

                self.putUploadedLayerResourceToResult(
                    qgs_map_layer, ngw_resource
                )

            elif ngw_resource.type_id == NGWWmsLayer.type_id:
                transparency = None
                if layer_tree_item.layer().type() == LayerType.Raster:
                    transparency = (
                        100
                        - 100 * layer_tree_item.layer().renderer().opacity()
                    )

                ngw_webmap_item.appendChild(
                    NGWWebMapLayer(
                        ngw_resource.resource_id,
                        ngw_resource.display_name,
                        is_visible=layer_tree_item.itemVisibilityChecked(),
                        transparency=transparency,
                        legend=layer_tree_item.isExpanded(),
                    )
                )

            elif ngw_resource.type_id == NGWBaseMap.type_id:
                qgs_map_layer = layer_tree_item.layer()
                assert qgs_map_layer is not None
                opacity = None
                if isinstance(qgs_map_layer, QgsRasterLayer):
                    qgs_raster_layer = cast(QgsRasterLayer, qgs_map_layer)
                    renderer = qgs_raster_layer.renderer()
                    if renderer is not None:
                        opacity = renderer.opacity()
                ngw_webmap_basemaps.append(
                    WebMapBaseMap(
                        ngw_resource.resource_id,
                        ngw_resource.display_name,
                        layer_tree_item.isVisible(),
                        opacity=opacity,
                    )
                )

            elif ngw_resource.type_id == NGWPointCloudLayer.type_id:
                qgs_map_layer = layer_tree_item.layer()
                assert qgs_map_layer is not None
                self.putUploadedLayerResourceToResult(
                    qgs_map_layer,
                    cast(NGWPointCloudLayer, ngw_resource),
                )

    def update_layer(self, qgsLayerTreeItem, ngwVectorLayer):
        self.overwriteQGISMapLayer(qgsLayerTreeItem.layer(), ngwVectorLayer)
        self.putEditedResourceToResult(ngwVectorLayer)

        for child in ngwVectorLayer.get_children():
            if isinstance(child, NGWQGISVectorStyle):
                self.updateStyle(qgsLayerTreeItem.layer(), child)

    def add_group(
        self,
        ngw_resource_group,
        qgsLayerTreeGroup: QgsLayerTreeGroup,
        ngw_webmap_item,
        ngw_webmap_basemaps,
    ) -> None:
        self._raise_if_canceled()
        ngw_resource_child_group = self._groups[qgsLayerTreeGroup]

        ngw_webmap_child_group = NGWWebMapGroup(
            ngw_resource_child_group.display_name,
            qgsLayerTreeGroup.isExpanded(),
            qgsLayerTreeGroup.isMutuallyExclusive(),
            qgsLayerTreeGroup.itemVisibilityChecked(),
        )
        ngw_webmap_item.appendChild(ngw_webmap_child_group)

        self.process_one_level_of_layers_tree(
            qgsLayerTreeGroup.children(),
            ngw_resource_child_group,
            ngw_webmap_child_group,
            ngw_webmap_basemaps,
        )

        ngw_resource_child_group.update()  # in order to update group items: if they have children items they should become expandable


class QGISProjectUploader(QGISResourcesUploader):
    """
    if new_group_name is None  -- Update mode

    Update:
    1. Add new
    2. Rewrite current (vector only)
    3. Remove
    4. Update map

    Update Ext (future):
    Calculate mapping of qgislayer to ngw resource
    Show map for user to edit anf cofirm it
    """

    def __init__(
        self,
        new_group_name: str,
        parent_group_resource: NGWGroupResource,
        iface: QgisInterface,
        ngw_version,
        create_webmap: bool = True,
    ) -> None:
        qgs_layer_tree_nodes = QgsProject.instance().layerTreeRoot().children()
        super().__init__(
            qgs_layer_tree_nodes, parent_group_resource, iface, ngw_version
        )
        self.new_group_name = new_group_name
        self.should_create_webmap = create_webmap

    def _do(self):
        self._raise_if_canceled()
        self._find_lookup_tables()
        self._raise_if_canceled()
        self._check_quote(add_map=True)
        self._raise_if_canceled()

        new_group_name = self.unique_resource_name(
            self.new_group_name, self.parent_group_resource
        )
        ngw_group_resource = ResourceCreator.create_group(
            self.parent_group_resource,
            new_group_name,
            feedback=self._feedback,
        )
        self._raise_if_canceled()
        self.putAddedResourceToResult(
            ngw_group_resource, is_main=not self.should_create_webmap
        )
        self.parent_group_resource = ngw_group_resource

        self._add_group_tree()
        self._raise_if_canceled()
        self._add_lookup_tables()
        self._raise_if_canceled()

        ngw_webmap_root_group = NGWWebMapRoot()
        ngw_webmap_basemaps = []
        self._initialize_layer_progress()
        self.process_one_level_of_layers_tree(
            self.qgs_layer_tree_nodes,
            ngw_group_resource,
            ngw_webmap_root_group,
            ngw_webmap_basemaps,
        )
        self._raise_if_canceled()

        if self.should_create_webmap:
            ngw_webmap = self.create_webmap(
                ngw_group_resource,
                self.new_group_name + " — webmap",
                ngw_webmap_root_group.children,
                ngw_webmap_basemaps,
            )
            self._raise_if_canceled()
            self.putAddedResourceToResult(ngw_webmap, is_main=True)

        # The group was attached resources,  therefore, it is necessary to upgrade for get children flag
        ngw_group_resource.update()
        self._raise_if_canceled()
        self.parent_group_resource.update()
        self._raise_if_canceled()

    def create_webmap(
        self,
        ngw_resource,
        ngw_webmap_name,
        ngw_webmap_items,
        ngw_webmap_basemaps,
    ):
        self._layer_status(
            ngw_webmap_name,
            QgsApplication.translate("QGISResourceJob", "creating"),
        )

        canvas = self.iface.mapCanvas()
        canvas_color = canvas.canvasColor().name()
        basemap_background_color = (
            canvas_color[1:] if canvas_color.startswith("#") else canvas_color
        )
        extent = ExtentCalculator.from_canvas_extent(
            canvas.extent(),
            canvas.mapSettings().destinationCrs(),
            QgsProject.instance().crs(),
        )
        bbox = None
        if extent is not None:
            try:
                bbox = ExtentCalculator.to_webmap_extent(extent)
            except ValueError:
                logger.exception("Could not convert canvas extent")

        ngw_webmap_items_as_dicts = [
            item.toDict() for item in ngw_webmap_items
        ]
        if len(ngw_webmap_items) == 0 and len(ngw_webmap_basemaps) == 0:
            # fmt: off
            user_message = QgsApplication.translate(
                "QGISResourceJob",
                "Failed to load any resource to the NextGIS Web."
                " Webmap will not be created"
            )
            # fmt: on
            raise NgwError("Can't create webmap", user_message=user_message)

        return NGWWebMap.create_in_group(
            ngw_webmap_name,
            ngw_resource,
            ngw_webmap_items_as_dicts,
            ngw_webmap_basemaps,
            bbox,
            feedback=self._feedback,
            basemap_background_color=basemap_background_color,
        )


class MapForLayerCreater(QGISResourceJob):
    def __init__(self, ngw_layer, ngw_style_id):
        super().__init__()
        self.ngw_layer = ngw_layer
        self.ngw_style_id = ngw_style_id

    def _do(self):
        if self.ngw_layer.type_id == NGWWmsLayer.type_id:
            self.create4WmsLayer()
        else:
            self.create4VectorRasterLayer()

    def create4VectorRasterLayer(self):
        if self.ngw_style_id is None:
            if self.ngw_layer.type_id == NGWVectorLayer.type_id:
                ngw_style = ResourceCreator.create_default_vector_style(
                    self.ngw_layer,
                    feedback=self._feedback,
                )
                self.putAddedResourceToResult(ngw_style)
                self.ngw_style_id = ngw_style.resource_id

            if self.ngw_layer.type_id == NGWRasterLayer.type_id:
                ngw_style = self._defStyleForRaster(self.ngw_layer)
                self.putAddedResourceToResult(ngw_style)
                self.ngw_style_id = ngw_style.resource_id

        ngw_webmap_root_group = NGWWebMapRoot()
        ngw_webmap_root_group.appendChild(
            NGWWebMapLayer(
                self.ngw_style_id,
                self.ngw_layer.display_name,
                is_visible=True,
                transparency=None,
                legend=True,
            )
        )

        ngw_group = self.ngw_layer.get_parent()

        ngw_map_name = self.unique_resource_name(
            self.ngw_layer.display_name + "-map", ngw_group
        )
        ngw_resource = NGWWebMap.create_in_group(
            ngw_map_name,
            ngw_group,
            [item.toDict() for item in ngw_webmap_root_group.children],
            [],
            bbox=self.webmap_extent_from_ngw_resource(self.ngw_layer),
            feedback=self._feedback,
        )

        self.putAddedResourceToResult(ngw_resource, is_main=True)

    def create4WmsLayer(self):
        self.ngw_style_id = self.ngw_layer.resource_id

        ngw_webmap_root_group = NGWWebMapRoot()
        ngw_webmap_root_group.appendChild(
            NGWWebMapLayer(
                self.ngw_style_id,
                self.ngw_layer.display_name,
                is_visible=True,
                transparency=None,
                legend=True,
            )
        )

        ngw_group = self.ngw_layer.get_parent()

        ngw_map_name = self.unique_resource_name(
            self.ngw_layer.display_name + "-map", ngw_group
        )

        ngw_resource = NGWWebMap.create_in_group(
            ngw_map_name,
            ngw_group,
            [item.toDict() for item in ngw_webmap_root_group.children],
            [],
            feedback=self._feedback,
        )

        self.putAddedResourceToResult(ngw_resource, is_main=True)


class QGISStyleUpdater(QGISResourceJob):
    def __init__(self, qgs_map_layer, ngw_resource):
        super().__init__()
        self.qgs_map_layer = qgs_map_layer
        self.ngw_resource = ngw_resource

    def _do(self):
        # if self.ngw_resource.type_id == NGWVectorLayer.type_id:
        self.updateStyle(self.qgs_map_layer, self.ngw_resource)
        self.putEditedResourceToResult(self.ngw_resource)


class QGISStyleAdder(QGISResourceJob):
    def __init__(
        self,
        qgs_map_layer: QgsMapLayer,
        ngw_resource: NGWResource,
        style_name: Optional[str] = None,
    ):
        super().__init__()
        self.qgs_map_layer = qgs_map_layer
        self.ngw_resource = ngw_resource
        self.style_name = style_name

    def _do(self):
        style_manager = self.qgs_map_layer.styleManager()
        assert style_manager is not None

        source_style_name = style_manager.currentStyle()
        ngw_style = self.addStyle(
            self.ngw_resource,
            self.qgs_map_layer,
            source_style_name,
            self.style_name,
        )
        if ngw_style is None:
            return
        self.putAddedResourceToResult(ngw_style)


class NGWCreateWMSService(QGISResourceJob):
    def __init__(self, ngw_layer, ngw_group_resource, ngw_style_id):
        super().__init__()
        self.ngw_layer = ngw_layer
        self.ngw_group_resource = ngw_group_resource
        self.ngw_style_id = ngw_style_id

    def _do(self):
        if self.ngw_style_id is None:
            if self.ngw_layer.type_id == NGWVectorLayer.type_id:
                ngw_style = self._defStyleForVector(self.ngw_layer)
                self.putAddedResourceToResult(ngw_style)
                self.ngw_style_id = ngw_style.resource_id

            if self.ngw_layer.type_id == NGWRasterLayer.type_id:
                ngw_style = self._defStyleForRaster(self.ngw_layer)
                self.putAddedResourceToResult(ngw_style)
                self.ngw_style_id = ngw_style.resource_id

        ngw_wms_service_name = self.unique_resource_name(
            self.ngw_layer.display_name + " — WMS service",
            self.ngw_group_resource,
        )

        ngw_wfs_resource = NGWWmsService.create_in_group(
            ngw_wms_service_name,
            self.ngw_group_resource,
            [(self.ngw_layer, self.ngw_style_id)],
        )

        self.putAddedResourceToResult(ngw_wfs_resource, is_main=True)


class NGWUpdateVectorLayer(QGISResourceJob):
    def __init__(
        self, ngw_vector_layer: NGWVectorLayer, qgs_map_layer: QgsVectorLayer
    ):
        super().__init__()
        self.ngw_layer = ngw_vector_layer
        self.qgis_layer = qgs_map_layer

    def _do(self):
        self._raise_if_canceled()
        logger.debug(
            f'Replace "{self.ngw_layer.display_name}" layer features from layer "{self.qgis_layer.name()}")'
        )

        def uploadFileCallback(total_size, readed_size, value=None):
            self._layer_status(
                self.qgis_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(
                    int(
                        readed_size * 100 / total_size
                        if value is None
                        else value
                    )
                ),
            )

        self._ensure_no_geometry_supported(
            self.qgis_layer,
            self.ngw_layer.res_factory.connection,
            requires_versioning=self.ngw_layer.is_versioning_enabled,
        )

        if (
            self.isSuitableLayer(self.qgis_layer)
            == self.SUITABLE_LAYER_BAD_GEOMETRY
        ):
            raise JobError(
                f"Vector layer '{self.qgis_layer.name()}' has no suitable geometry"
            )

        filepath, old_fid_name, _ = self.prepareImportVectorFile(
            self.qgis_layer
        )
        self._raise_if_canceled()
        if filepath is None:
            raise JobError(f'Can\'t prepare layer "{self.qgis_layer.name()}"')

        connection = self.ngw_layer.res_factory.connection
        vector_file_desc = connection.tus_upload_file(
            filepath,
            uploadFileCallback,
            feedback=self._feedback,
        )
        self._raise_if_canceled()

        fid_fields = ["ngw_id", "id"]
        if old_fid_name is not None:
            fid_fields.append(old_fid_name)

        url = self.ngw_layer.get_absolute_api_url()
        params = dict(
            resource=dict(),
            vector_layer=dict(
                srs=dict(id=3857),
                source=vector_file_desc,
                fix_errors="LOSSY",
                skip_errors=True,
                skip_other_geometry_types=False,
                fid_source="AUTO",
                fid_field=",".join(fid_fields),
            ),
        )

        self._layer_status(
            self.ngw_layer.display_name,
            QgsApplication.translate("QGISResourceJob", "replacing features"),
        )

        was_versioning_enabled = self.ngw_layer.is_versioning_enabled
        if was_versioning_enabled:
            self.ngw_layer.set_versioning_enabled(False)

        replace_error: Optional[BaseException] = None
        try:
            connection.put(
                url,
                params=params,
                is_lunkwill=True,
                feedback=self._feedback,
            )
            self._raise_if_canceled()
        except Exception as error:
            replace_error = error
            raise
        finally:
            if was_versioning_enabled:
                try:
                    self.ngw_layer.set_versioning_enabled(True)
                except Exception as error:
                    if replace_error is None:
                        raise

                    logger.exception(
                        "Failed to restore versioning after vector layer "
                        "replacement error"
                    )
                    self.warningOccurred.emit(error)

        self.ngw_layer = self.ngw_layer.res_factory.get_resource(
            self.ngw_layer.resource_id
        )

        fields_aliases: Dict[str, Dict[str, str]] = {}
        for field in self.qgis_layer.fields():
            alias = field.alias()
            if len(alias) == 0:
                continue

            fields_aliases[field.name()] = dict(display_name=alias)

        if len(fields_aliases) > 0:
            self._layer_status(
                self.ngw_layer.display_name,
                QgsApplication.translate("QGISResourceJob", "adding aliases"),
            )

            try:
                self.ngw_layer.update_fields_params(fields_aliases)
            except Exception as error:
                self.warningOccurred.emit(error)

        self._layer_status(
            self.ngw_layer.display_name,
            QgsApplication.translate("QGISResourceJob", "finishing"),
        )
        os.remove(filepath)


class ResourcesDownloader(QGISResourceJob):
    __connection_id: str
    __resources_id: Iterable[int]

    def __init__(self, connection_id: str, resources_id: Iterable[int]):
        super().__init__()
        self.__connection_id = connection_id
        self.__resources_id = resources_id
        self._feedback = QgsFeedback()

    def _do(self):
        ngw_connection = QgsNgwConnection(self.__connection_id)
        resources_factory = NGWResourceFactory(ngw_connection)
        for resource_id in self.__resources_id:
            try:
                self.result.dangling_resources.append(
                    resources_factory.get_resource(
                        resource_id,
                        feedback=self._feedback,
                    )
                )
            except NgwError as error:
                if error.code not in (
                    ErrorCode.PermissionsError,
                    ErrorCode.AuthorizationError,
                ):
                    raise

                logger.warning(
                    "An permission error occurred during fetching resource"
                    f" (id={resource_id})"
                )

                self.result.not_permitted_resources.append(resource_id)


class NGWUpdateRasterLayer(QGISResourceJob):
    """
    Update NextGIS Web raster layer by replacing its source with a new file.

    :param ngw_raster_layer: NGW raster layer resource to be updated.
    :type ngw_raster_layer: NGWRasterLayer
    :param qgs_map_layer: QGIS raster layer providing new data.
    :type qgs_map_layer: QgsRasterLayer
    """

    def __init__(
        self, ngw_raster_layer: NGWRasterLayer, qgs_map_layer: QgsRasterLayer
    ) -> None:
        """
        Initialize update job for a raster layer.
        """
        super().__init__()
        self.ngw_layer = ngw_raster_layer
        self.qgis_layer = qgs_map_layer

    def _do(self) -> None:
        """
        Prepare raster file, upload it and instruct NGW to replace the layer.
        """
        self._raise_if_canceled()
        logger.debug(
            f'Replace "{self.ngw_layer.display_name}" layer '
            f'from layer "{self.qgis_layer.name()}")'
        )

        def upload_file_callback(
            total_size: int, readed_size: int, value: Optional[int] = None
        ) -> None:
            percent = (
                int(readed_size * 100 / total_size) if value is None else value
            )
            self._layer_status(
                self.qgis_layer.name(),
                QgsApplication.translate(
                    "QGISResourceJob", "uploading ({}%)"
                ).format(percent),
            )

        if self._is_mbtiles_layer(self.qgis_layer):
            raise JobError(
                f"Raster layer '{self.qgis_layer.name()}' is not supported "
                "for upload"
            )

        if (
            self.isSuitableLayer(self.qgis_layer)
            == self.SUITABLE_LAYER_UNSUPPORTED
        ):
            raise JobError(
                f"Raster layer '{self.qgis_layer.name()}' is not supported "
                "for upload"
            )

        if not self.qgis_layer.crs().isValid():
            raise JobError(
                f"Raster layer '{self.qgis_layer.name()}' has no spatial "
                "reference"
            )

        is_ok, file_path = self.prepareImportRasterFile(self.qgis_layer)
        self._raise_if_canceled()
        if not is_ok:
            raise JobError(f'Can\'t prepare layer "{self.qgis_layer.name()}"')

        connection = self.ngw_layer.res_factory.connection
        raster_file_desc = connection.tus_upload_file(
            file_path,
            upload_file_callback,
            feedback=self._feedback,
        )
        self._raise_if_canceled()

        url = self.ngw_layer.get_absolute_api_url()
        params = dict(
            resource=dict(
                cls=NGWRasterLayer.type_id,
            ),
            raster_layer=dict(
                source=raster_file_desc,
            ),
        )

        connection.put(
            url,
            params=params,
            is_lunkwill=True,
            feedback=self._feedback,
        )
        self._raise_if_canceled()

        self.ngw_layer = self.ngw_layer.res_factory.get_resource(
            self.ngw_layer.resource_id
        )

        self._layer_status(
            self.ngw_layer.display_name,
            QgsApplication.translate("QGISResourceJob", "finishing"),
        )

        # remove temporary file if it exists
        tmp_file = Path(file_path)
        if tmp_file.exists():
            tmp_file.unlink()
