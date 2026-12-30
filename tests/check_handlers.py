"""Self-check of the request error handling.

uv run --project assets/lambda --with boto3 python tests/check_handlers.py
"""

import importlib
import io
import os
import pathlib
import sys

from PIL import Image

LAMBDA_DIR = pathlib.Path(__file__).parents[1] / "assets/lambda"
os.chdir(LAMBDA_DIR)
sys.path.insert(0, str(LAMBDA_DIR))
os.environ.update(
    FLASK_SECRET_KEY="x", STATIC_WEB_URL="https://static", LOG_LEVEL="ERROR"
)
handlers = importlib.import_module("lambda-handlers")
handlers.upload_pdf_to_s3 = lambda buf, file_type: "https://static/x.pdf"
client = handlers.flask_app.test_client()

DIVIDERS = {
    "expansions": "dominion2ndEdition",
    "pagesize": "Letter",
    "tabwidth": "4",
    "back_offset": "0",
    "back_offset_height": "0",
    "horizontal_gap": "0",
    "vertical_gap": "0",
}
BOX = {"width": "7", "height": "9", "depth": "4"}

for path in ("/", "/advanced/", "/tuckboxes/", "/chitboxes/", "/preview/tuckboxes/"):
    for junk in ({}, {"0": "x"}):
        assert client.post(path, data=junk).status_code == 400, path
assert client.post("/no-such-page", data={}).status_code == 404
for path in ("/advanced", "/tuckboxes", "/chitboxes"):
    assert client.get(path).status_code == 200, path

log = io.StringIO()
sink = handlers.logger.add(log, level="INFO")
client.get("/no-such%0Apage")
handlers.logger.remove(sink)
assert r"404: GET '/no-such\npage'" in log.getvalue(), log.getvalue()

assert client.post("/", data=DIVIDERS).status_code == 302
no_cards = {**DIVIDERS, "edition": "removed"}
r = client.post("/", data=no_cards)
assert r.status_code == 200 and "No cards match" in r.text
r = client.post("/preview/dominion_dividers/", data=no_cards)
assert "No cards match" in r.json["error"]

# Noise is the worst case for the size of the preview
jpeg = io.BytesIO()
Image.frombytes("RGB", (2000, 2000), os.urandom(12_000_000)).save(jpeg, "JPEG")
jpeg = jpeg.getvalue()


def preview_box(*images):
    fields = ("front_image", "side_image", "back_image", "end_image")
    files = {f: (io.BytesIO(i), "a.jpg") for f, i in zip(fields, images)}
    return client.post("/preview/tuckboxes/", data={**BOX, **files})


r = preview_box(jpeg, jpeg, jpeg, jpeg)
assert "preview_pdf" in r.json and len(r.data) < 6_000_000, len(r.data)
for broken in (b"%PDF-1.4", jpeg[: len(jpeg) // 2]):
    assert "damaged image" in preview_box(broken).json["error"]

for field in ("front_image", "side_image", "back_image", "end_image"):
    files = {field: (io.BytesIO(jpeg), "a.jpg")}
    r = client.post("/preview/tuckboxes/", data={**BOX, **files})
    assert len(r.data) > 100_000, f"{field} is not in the PDF"

for cardsize, thickness in (
    ("Unsleeved", 2.0),
    ("Sleeved - Thin", 2.4),
    ("Sleeved - Thick", 3.2),
):
    data = {**DIVIDERS, "cardsize": cardsize}
    with handlers.flask_app.test_request_context("/", method="POST", data=data):
        options = handlers.DomDivForm().clean_options()
    assert options.thickness == thickness, (cardsize, options.thickness)
print("ok")
