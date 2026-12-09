# ============================================
# ShamrockLeads — OSINT Worker v2
# Writable FS: Maigret · Sherlock · Blackbird · SpiderFoot · Ignorant · Holehe · Toutatis · GHunt · h8mail
# Internal network only (no published ports)
# ============================================
FROM python:3.12-slim

LABEL maintainer="Shamrock Active Software"
LABEL description="ShamrockLeads OSINT Worker v2 (Maigret + Sherlock + Blackbird + SpiderFoot + Ignorant + Holehe + Toutatis + GHunt + h8mail)"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/appuser \
    BLACKBIRD_DIR=/opt/blackbird \
    MAIGRET_PATH=/usr/local/bin/maigret \
    MAIGRET_PYTHON=/opt/venvs/maigret/bin/python \
    GHUNT_PYTHON=/opt/venvs/ghunt/bin/python \
    TOOKIE_PATH=/opt/tookie-osint/brib.py \
    TOOKIE_PYTHON=/opt/venvs/tookie/bin/python \
    SPIDERFOOT_PYTHON=/opt/venvs/spiderfoot/bin/python \
    BLACKBIRD_PYTHON=/opt/venvs/blackbird/bin/python \
    SHERLOCK_PATH=/usr/local/bin/sherlock

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl git gcc libffi-dev exiftool \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY osint-worker/requirements.txt /app/requirements.txt
# App interpreter only. Maigret (lxml>=6), GHunt (httpx<0.28), Selenium 4.54
# (certifi/urllib3), SpiderFoot (lxml<5), and Blackbird (pillow/rich/certifi)
# each get their own venv so `pip check` here stays clean.
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && pip check

# ── Maigret 0.6.7 (own venv: lxml>=6) ─────────────────────────────────
RUN python -m venv /opt/venvs/maigret \
    && /opt/venvs/maigret/bin/pip install --no-cache-dir "maigret==0.6.7" \
    && /opt/venvs/maigret/bin/pip check \
    && ln -sfn /opt/venvs/maigret/bin/maigret /usr/local/bin/maigret \
    && /opt/venvs/maigret/bin/python -c "import lxml.etree, maigret; assert lxml.etree.LXML_VERSION >= (6, 0, 0), lxml.etree.LXML_VERSION"

# ── Tookie-OSINT + Selenium 4.54 (own venv: certifi/urllib3) ──────────
# brib.py imports selenium. Pin the version that the shared env rejected.
RUN git clone --depth 1 https://github.com/alfredredbird/tookie-osint /opt/tookie-osint \
    && python -m venv /opt/venvs/tookie \
    && /opt/venvs/tookie/bin/pip install --no-cache-dir -r /opt/tookie-osint/requirements.txt "selenium==4.54.0" \
    && /opt/venvs/tookie/bin/pip check \
    && /opt/venvs/tookie/bin/python -c "import selenium; assert selenium.__version__.startswith('4.54.'), selenium.__version__"

# ── Sherlock (compatible with the app interpreter) ────────────────────
RUN pip install --no-cache-dir sherlock-project \
    && pip check \
    || echo "WARNING: sherlock install failed"

# ── SpiderFoot (own venv: lxml<5). Best-effort; never touches the app env.
RUN git clone --depth 1 https://github.com/smicallef/spiderfoot /opt/spiderfoot \
    && python -m venv /opt/venvs/spiderfoot \
    && /opt/venvs/spiderfoot/bin/pip install --no-cache-dir -r /opt/spiderfoot/requirements.txt \
    && chmod +x /opt/spiderfoot/sf.py \
    && /opt/venvs/spiderfoot/bin/pip check \
    || echo "WARNING: spiderfoot install failed"

# ── Ignorant 1.2 (GPL-3) — console script only, not imported by application code ──
# Does not alert the target number. Instagram, Snapchat, and Amazon.
RUN pip install --no-cache-dir "ignorant==1.2" \
    && python -c "import importlib.metadata as m; assert m.version('ignorant')=='1.2'" \
    && command -v ignorant

# ── Holehe 1.61 (GPL-3) — console script only, not imported by application code ──
# Does not alert the target address.
RUN pip install --no-cache-dir "holehe==1.61" \
    && python -c "import importlib.metadata as m; assert m.version('holehe')=='1.61'" \
    && command -v holehe

# ── PhoneInfoga 2.11.0 (GPL-3) — pinned binary, not vendored source ──
ARG PHONEINFOGA_VERSION=2.11.0
ARG TARGETARCH
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) ASSET=phoneinfoga_Linux_x86_64.tar.gz; SHA=6173dfc4ec009a6fe688068bac5a250646f5a8f56409098f5edcc7e404b12a52 ;; \
      arm64) ASSET=phoneinfoga_Linux_arm64.tar.gz; SHA=bc8ed51e3e20fe4b82999aac16a7925f783562346563ba4b26e33c90434cd58b ;; \
      *) echo "unsupported PhoneInfoga arch ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/phoneinfoga.tgz "https://github.com/sundowndev/phoneinfoga/releases/download/v${PHONEINFOGA_VERSION}/${ASSET}"; \
    echo "${SHA}  /tmp/phoneinfoga.tgz" | sha256sum -c -; \
    tar -xzf /tmp/phoneinfoga.tgz -C /usr/local/bin phoneinfoga; \
    chmod 755 /usr/local/bin/phoneinfoga; \
    rm -f /tmp/phoneinfoga.tgz; \
    /usr/local/bin/phoneinfoga version

# ── WhatsMyName dataset, pinned commit, CC BY-SA 4.0 ──
ENV WMN_DATA_PATH=/opt/wmn/wmn-data.json \
    WMN_DATA_COMMIT=abcb19d6809f0e963e353819c571133b45b6a106
RUN mkdir -p /opt/wmn \
    && curl -fsSL -o /opt/wmn/wmn-data.json \
         "https://raw.githubusercontent.com/WebBreacher/WhatsMyName/${WMN_DATA_COMMIT}/wmn-data.json" \
    && python -c "import json; d=json.load(open('/opt/wmn/wmn-data.json')); assert len(d.get('sites') or [])>100"

# ── Toutatis (IG username enrichment) — package required; runtime needs cookie ──
# Set INSTAGRAM_SESSION_ID / TOUTATIS_SESSION_ID on the worker to enable scans.
RUN pip install --no-cache-dir "toutatis>=1.31" phonenumbers pycountry \
    && python -c "import toutatis; from toutatis.core import getInfo, advanced_lookup"

# ── Instaloader (IG profile bio, avatar & metrics) ────────────────────
RUN pip install --no-cache-dir instaloader \
    && python -c "import instaloader"

# ── GHunt 2.3.4 (own venv: httpx<0.28, pillow<11, rich<14) ────────────
# Login and `ghunt email` run with this interpreter. creds.m stays under HOME.
RUN python -m venv /opt/venvs/ghunt \
    && /opt/venvs/ghunt/bin/pip install --no-cache-dir "ghunt==2.3.4" \
    && /opt/venvs/ghunt/bin/pip check \
    && ln -sfn /opt/venvs/ghunt/bin/ghunt /usr/local/bin/ghunt \
    && /opt/venvs/ghunt/bin/python -c "import ghunt, httpx; parts=tuple(int(p) for p in httpx.__version__.split('.')[:2]); assert parts < (0, 28), httpx.__version__"

# ── h8mail (email breach hunter) — does not email the target ──
RUN pip install --no-cache-dir "h8mail>=2.5.0" \
    && python -c "import h8mail"

# ── Blackbird (own venv: pillow==11.3, rich==14, certifi/urllib3 pins) ─
RUN git clone --depth 1 https://github.com/p1ngul1n0/blackbird /opt/blackbird \
    && python -m venv /opt/venvs/blackbird \
    && /opt/venvs/blackbird/bin/pip install --no-cache-dir -r /opt/blackbird/requirements.txt \
    && chmod +x /opt/blackbird/blackbird.py \
    && curl -fsSL -o /opt/blackbird/data/wmn-data.json \
         "https://raw.githubusercontent.com/WebBreacher/WhatsMyName/${WMN_DATA_COMMIT}/wmn-data.json" \
    && test -s /opt/blackbird/data/wmn-data.json \
    && mkdir -p /opt/blackbird/results /opt/blackbird/logs \
    && /opt/venvs/blackbird/bin/pip check \
    || echo "WARNING: blackbird install failed"

COPY osint-worker/ /app/

# App interpreter must be conflict-free. Isolated tools are checked in their venvs.
# GHunt and Maigret are console scripts on PATH; their modules are not imported here.
RUN set -eu; \
    echo "=== app interpreter ==="; \
    pip check; \
    echo "app: pip check OK"; \
    echo "=== maigret ==="; \
    /opt/venvs/maigret/bin/pip check; \
    echo "maigret: pip check OK"; \
    echo "=== ghunt ==="; \
    /opt/venvs/ghunt/bin/pip check; \
    echo "ghunt: pip check OK"; \
    echo "=== tookie/selenium ==="; \
    /opt/venvs/tookie/bin/pip check; \
    echo "tookie: pip check OK"; \
    python -c "\
import toutatis, h8mail, os, shutil; \
from runners import resolve_ignorant, resolve_toutatis, resolve_holehe, resolve_ghunt, resolve_h8mail, resolve_maigret_cmd, probe_tools; \
assert resolve_ignorant() not in (None, 'python-module'), resolve_ignorant(); \
assert resolve_toutatis(), 'toutatis not resolvable'; \
assert resolve_holehe(), 'holehe not resolvable'; \
assert resolve_ghunt() not in (None, 'python-module'), resolve_ghunt(); \
assert resolve_maigret_cmd() not in (None, 'python-module'), resolve_maigret_cmd(); \
assert resolve_h8mail(), 'h8mail not resolvable'; \
assert os.access('/opt/venvs/ghunt/bin/python', os.X_OK); \
assert os.access('/opt/venvs/maigret/bin/python', os.X_OK); \
assert os.access('/opt/venvs/tookie/bin/python', os.X_OK); \
p = probe_tools(); \
assert p['ignorant']['available'] is True, p['ignorant']; \
assert p['toutatis']['package_installed'] is True, p['toutatis']; \
assert p['holehe']['available'] is True, p['holehe']; \
assert p['ghunt']['package_installed'] is True, p['ghunt']; \
assert p['maigret']['available'] is True, p['maigret']; \
assert p['h8mail']['available'] is True, p['h8mail']; \
assert p['exiftool']['available'] is True, p['exiftool']; \
assert p['phone_intel']['available'] is True, p['phone_intel']; \
assert p['whatsmyname']['available'] is True, p['whatsmyname']; \
assert shutil.which('phoneinfoga'), 'phoneinfoga binary missing'; \
assert shutil.which('ghunt'), 'ghunt console script missing'; \
assert shutil.which('maigret'), 'maigret console script missing'; \
print('OSINT engines OK:', p['version'])"; \
    /opt/venvs/ghunt/bin/python -c "import ghunt"; \
    /opt/venvs/maigret/bin/python -c "import maigret, lxml.etree; assert lxml.etree.LXML_VERSION >= (6, 0, 0)"; \
    /opt/venvs/tookie/bin/python -c "import selenium"

RUN groupadd -r appuser && \
    useradd -r -g appuser -s /sbin/nologin -m -d /home/appuser appuser && \
    mkdir -p /opt/spiderfoot /home/appuser/.malfrats/ghunt /opt/h8mail-breaches && \
    chown -R appuser:appuser /app /home/appuser /opt/blackbird /opt/spiderfoot /opt/h8mail-breaches /opt/wmn /opt/venvs

USER appuser

EXPOSE 5065

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:5065/health || exit 1

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "5065", "--workers", "1", "--log-level", "info"]
