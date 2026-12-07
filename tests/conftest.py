import pytest


@pytest.fixture
def tmp_install(tmp_path):
    """Carpeta de instalación temporal con datos/ y results/ creadas."""
    (tmp_path / "datos").mkdir()
    (tmp_path / "results").mkdir()
    return tmp_path
