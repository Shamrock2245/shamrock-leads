# OSINT sweep licenses and deploy notes

These tools stay admin-only. Results are unverified leads, not a consumer report, and are not for credit, employment, insurance, tenant screening, or any other FCRA purpose. They are not a DPPA motor-vehicle record.

| Piece | Upstream | Version pin | License | How Shamrock runs it |
| --- | --- | --- | --- | --- |
| Maigret | soxoj/maigret | existing worker pin `maigret` in `osint-worker/requirements.txt` | MIT | Separate CLI process (already) |
| WhatsMyName | WebBreacher/WhatsMyName commit `abcb19d6809f0e963e353819c571133b45b6a106` | `WMN_DATA_COMMIT` in `osint-worker/Dockerfile` | CC BY-SA 4.0 (dataset) | Shamrock checker in `osint-worker/identity_sweep.py`. The dataset file is downloaded at image build. We do not copy checker source from another project. |
| Holehe | megadose/holehe | `holehe==1.61` | GPL-3.0 | Console script only. `runners.py` does not import `holehe`. |
| PhoneInfoga | sundowndev/phoneinfoga | `2.11.0` with checksums in the worker Dockerfile | GPL-3.0 | `/usr/local/bin/phoneinfoga scan`. Source is not vendored. |
| Ignorant | megadose/ignorant | existing `ignorant` pin | GPL-3.0 | Still imported in-process. See the decision note below. |

## What has to be rebuilt

`docker-compose.yml` and the deploy workflows were not edited. The worker image will not contain PhoneInfoga or the pinned dataset until the OSINT worker image is rebuilt from `osint-worker/Dockerfile` and the `osint-worker` container is recreated.

```bash
docker compose build osint-worker
docker compose up -d osint-worker
```

Until that rebuild, Phone Intel still returns the offline parse and marks PhoneInfoga `unavailable`. WhatsMyName scans fail closed with "dataset not found". Holehe fails closed until the `holehe` script from 1.61 is on the worker PATH.

No new secrets. PhoneInfoga may use a `NUMVERIFY_API_KEY` already present in the worker environment. It does not call or text the number.

## Decision still open

Ignorant is also GPL-3 and is still imported inside the worker process. Holehe was moved to a subprocess in this change. Brendan can choose whether Ignorant should get the same split.
