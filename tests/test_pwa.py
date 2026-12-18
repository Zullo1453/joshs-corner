
import json
from PIL import Image

def test_manifest_and_icons(client):
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    data = json.loads(manifest.data)
    assert data["start_url"] == "/" and data["scope"] == "/"
    assert data["display"] == "standalone"
    from io import BytesIO
    for icon in data["icons"]:
        response = client.get(icon["src"])
        assert response.status_code == 200
        with Image.open(BytesIO(response.data)) as image:
            assert image.size == tuple(map(int, icon["sizes"].split("x")))
    assert b'manifest.webmanifest' in client.get("/").data
