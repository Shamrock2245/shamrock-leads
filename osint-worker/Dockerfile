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
    TOOKIE_PATH=/opt/tookie-osint/brib.py \
    SHERLOCK_PATH=/usr/local/bin/sherlock

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl git gcc libffi-dev exiftool \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY osint-worker/requirements.txt /app/requirements.txt
# requirements.txt includes ignorant + holehe + toutatis (+ httpx/trio/phonenumbers/…)
RUN pip install --no-cache-dir -r /app/requirements.txt

# ── Maigret ───────────────────────────────────────────────────────────
RUN pip install --no-cache-dir maigret \
    || echo "WARNING: maigret install failed"

# ── Tookie-OSINT ──────────────────────────────────────────────────────
RUN git clone --depth 1 https://github.com/alfredredbird/tookie-osint /opt/tookie-osint \
    && (pip install --no-cache-dir -r /opt/tookie-osint/requirements.txt || true) \
    || echo "WARNING: tookie-osint install failed"

# ── Sherlock ──────────────────────────────────────────────────────────
RUN pip install --no-cache-dir sherlock-project \
    || echo "WARNING: sherlock install failed"

# ── SpiderFoot ────────────────────────────────────────────────────────
RUN git clone --depth 1 https://github.com/smicallef/spiderfoot /opt/spiderfoot \
    && pip install --no-cache-dir -r /opt/spiderfoot/requirements.txt \
    && chmod +x /opt/spiderfoot/sf.py \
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

# ── GHunt (Google account OSINT) — package required; runtime needs `ghunt login` ──
# ghunt 2.2.1–2.3.4 Require-Dist httpx[http2]<0.28 (2.3.0 and 2.3.1 were never
# published). A joint pin with httpx>=0.28.1 is ResolutionImpossible and failed
# the Hetzner image build. GHunt only subclasses httpx.AsyncClient. Install the
# 2.3.4 wheel without that cap, then its other deps, and keep httpx[http2]>=0.28.1.
RUN pip install --no-cache-dir --no-deps "ghunt==2.3.4" \
    && python -c "import importlib.metadata as md,subprocess,sys; reqs=[raw.split(';',1)[0].strip() for raw in (md.requires('ghunt') or []) if not raw.split(';',1)[0].strip().lower().startswith('httpx')]; reqs.append('httpx[http2]>=0.28.1'); subprocess.check_call([sys.executable,'-m','pip','install','--no-cache-dir',*reqs])" \
    && python -c "import ghunt, httpx; parts=tuple(int(p) for p in httpx.__version__.split('.')[:2]); assert parts>=(0,28), httpx.__version__"

# ── h8mail (email breach hunter) — does not email the target ──
RUN pip install --no-cache-dir "h8mail>=2.5.0" \
    && python -c "import h8mail"

# ── Blackbird ─────────────────────────────────────────────────────────
RUN git clone --depth 1 https://github.com/p1ngul1n0/blackbird /opt/blackbird \
    && pip install --no-cache-dir -r /opt/blackbird/requirements.txt \
    && chmod +x /opt/blackbird/blackbird.py \
    && curl -fsSL -o /opt/blackbird/data/wmn-data.json \
         "https://raw.githubusercontent.com/WebBreacher/WhatsMyName/${WMN_DATA_COMMIT}/wmn-data.json" \
    && test -s /opt/blackbird/data/wmn-data.json \
    && mkdir -p /opt/blackbird/results /opt/blackbird/logs \
    || echo "WARNING: blackbird install failed"

COPY osint-worker/ /app/

# Final import smoke (catches COPY overwriting nothing; packages must resolve)
RUN python -c "\
import toutatis, ghunt, h8mail, shutil; \
from runners import resolve_ignorant, resolve_toutatis, resolve_holehe, resolve_ghunt, resolve_h8mail, probe_tools; \
assert resolve_ignorant() not in (None, 'python-module'), resolve_ignorant(); \
assert resolve_toutatis(), 'toutatis not resolvable'; \
assert resolve_holehe(), 'holehe not resolvable'; \
assert resolve_ghunt(), 'ghunt not resolvable'; \
assert resolve_h8mail(), 'h8mail not resolvable'; \
p = probe_tools(); \
assert p['ignorant']['available'] is True, p['ignorant']; \
assert p['toutatis']['package_installed'] is True, p['toutatis']; \
assert p['holehe']['available'] is True, p['holehe']; \
assert p['ghunt']['package_installed'] is True, p['ghunt']; \
assert p['h8mail']['available'] is True, p['h8mail']; \
assert p['exiftool']['available'] is True, p['exiftool']; \
assert p['phone_intel']['available'] is True, p['phone_intel']; \
assert p['whatsmyname']['available'] is True, p['whatsmyname']; \
assert resolve_holehe() not in (None, 'python-module'), resolve_holehe(); \
assert shutil.which('phoneinfoga'), 'phoneinfoga binary missing'; \
print('OSINT engines OK:', p['version'])"

RUN groupadd -r appuser && \
    useradd -r -g appuser -s /sbin/nologin -m -d /home/appuser appuser && \
    mkdir -p /opt/spiderfoot /home/appuser/.malfrats/ghunt /opt/h8mail-breaches && \
    chown -R appuser:appuser /app /home/appuser /opt/blackbird /opt/spiderfoot /opt/h8mail-breaches /opt/wmn

USER appuser

EXPOSE 5065

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:5065/health || exit 1

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "5065", "--workers", "1", "--log-level", "info"]
