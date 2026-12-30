#!/bin/sh
# Resolves requirements.lock and requirements-dev.lock. Run it inside the Python
# image pinned in the Dockerfile, in a directory holding only pyproject.toml and
# this file, then copy both lock files back.
set -eu
# Only releases published before this moment are considered.
CUTOFF=2026-06-04T00:00:00Z
# Security fixes may be newer than CUTOFF, but stay within the locked major version.
SECURITY_CUTOFF=2026-12-16T00:00:00Z
SECURITY="aiohttp<4 aiosmtplib<6 anyio<5 authlib<2 certifi cryptography<49 dnspython<3
  fastmcp<4 fastmcp-slim<4 joserfc<2 langgraph-sdk<0.5 langsmith<0.9 lxml-html-clean<0.5
  mcp<2 multidict<7 opentelemetry-api<2 orjson<4 pillow<14 pip<27 pyasn1<0.7 pydantic-settings<3
  pyjwt<3 python-multipart<0.1 soupsieve<3 starlette<2 urllib3<3 yarl<2"
EXTRA=""
: > constraints.txt
for spec in $SECURITY; do
  EXTRA="$EXTRA --exclude-newer-package ${spec%%<*}=$SECURITY_CUTOFF"
  echo "$spec" >> constraints.txt
done
# moviepy declares pillow<12, but only pillow 13 fixes memory errors in images that
# users upload inside spreadsheets. The lock therefore installs with --no-deps.
echo "pillow>=13,<14" > overrides.txt
pip install -q uv==0.14.0
O="--python-version 3.12 --override overrides.txt --exclude-newer $CUTOFF $EXTRA --generate-hashes"
uv pip compile pyproject.toml -c constraints.txt $O -o requirements.lock
uv pip compile pyproject.toml --extra dev -c constraints.txt -c requirements.lock $O -o requirements-dev.lock
