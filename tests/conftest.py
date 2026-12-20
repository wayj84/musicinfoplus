from unittest.mock import patch

import httpx
import pytest

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


FETCHED: list[str] = []


@pytest.fixture(autouse=True)
def fake_image_download():
    FETCHED.clear()

    async def fake_fetch(self, url):
        FETCHED.append(url)
        return httpx.Response(200, content=b"\xff\xd8\xffJPEGDATA", headers={"content-type": "image/jpeg"})

    with patch("custom_components.musicinfoplus.image.MusicInfoImage._fetch_url", fake_fetch):
        yield
