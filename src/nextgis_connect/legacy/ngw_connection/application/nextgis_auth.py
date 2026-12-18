import importlib.util
from urllib.parse import urlparse

from qgis.core import QgsApplication

from nextgis_connect.legacy.ngw_connection.domain.connection import (
    NgwConnection,
)
from nextgis_connect.platform.qgis.compat import parse_version

HAS_NGSTD = importlib.util.find_spec("ngstd") is not None
NGAccess = None
ngstd = None
if HAS_NGSTD:
    import ngstd  # type: ignore
    from ngstd.framework import NGAccess  # type: ignore


class NextgisQgisUserAvailability:
    AUTH_CONFIG_ID = "NextGIS"
    AUTH_METHOD = "NextGIS"
    UNSUPPORTED_ENDPOINT_PREFIX = "my.nextgis"

    @classmethod
    def is_available(cls) -> bool:
        if not HAS_NGSTD or NGAccess is None:
            return False

        auth_manager = QgsApplication.authManager()
        if auth_manager.isDisabled():
            return False

        if (
            auth_manager.configAuthMethodKey(cls.AUTH_CONFIG_ID)
            != cls.AUTH_METHOD
        ):
            return False

        access = NGAccess.instance()
        if not access.isUserAuthorized():
            return False

        host = urlparse(access.endPoint()).hostname
        return host is not None and not host.startswith(
            cls.UNSUPPORTED_ENDPOINT_PREFIX
        )


def _ngstd_supports_cog() -> bool:
    version = getattr(ngstd, "__version__", None)
    if not isinstance(version, str):
        return False
    try:
        return parse_version(version) >= parse_version("1.3.0")
    except ValueError:
        return False


def supports_cog(connection: NgwConnection) -> bool:
    if connection.auth_config_id == NextgisQgisUserAvailability.AUTH_CONFIG_ID:
        return (
            _ngstd_supports_cog()
            and NextgisQgisUserAvailability.is_available()
        )
    return connection.auth_config_id is None or connection.method == "Basic"
