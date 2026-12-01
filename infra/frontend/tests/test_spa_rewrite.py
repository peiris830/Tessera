"""Run the CloudFront Function's JavaScript (inline in template.yaml) in Node.

CloudFront's cloudfront-js-2.0 runtime is a restricted JavaScript engine, not Node, but this
handler uses only basic string methods that behave the same in both. Skipped without Node.
"""

import json
import shutil
import subprocess

import pytest
from cfn import props

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")

HARNESS = """
const handler = new Function(CODE + '\\nreturn handler;')();
const out = URIS.map((uri) => {
  const request = { method: 'GET', uri, querystring: { code: { value: 'abc' } }, headers: {} };
  return handler({ version: '1.0', context: { eventType: 'viewer-request' }, request });
});
process.stdout.write(JSON.stringify(out));
"""


def run(uris: list[str]) -> list[dict]:
    code = props("SpaRewriteFunction")["FunctionCode"]
    script = f"const CODE = {json.dumps(code)};\nconst URIS = {json.dumps(uris)};\n{HARNESS}"
    result = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=True, timeout=30
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "uri",
    [
        "/",
        "/events/6f1c2b9e-3d4a-4b5c-9d8e-7f6a5b4c3d2e",
        "/organiser/events",
        "/organiser/events/new",
        "/auth/callback",
        "/no-such-page/",
    ],
)
def test_app_routes_get_index_html(uri: str):
    (request,) = run([uri])
    assert request["uri"] == "/index.html"


@pytest.mark.parametrize(
    "uri", ["/index.html", "/favicon.svg", "/assets/index-B2x9Kd.js", "/assets/index-Q1w.css"]
)
def test_real_files_pass_through(uri: str):
    (request,) = run([uri])
    assert request["uri"] == uri


def test_rest_of_the_request_is_untouched():
    (request,) = run(["/auth/callback"])
    assert request["querystring"] == {"code": {"value": "abc"}}  # OAuth code survives
    assert request["method"] == "GET"
