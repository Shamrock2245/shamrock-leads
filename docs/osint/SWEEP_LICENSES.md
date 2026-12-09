# OSINT sweep licenses and deploy notes

These tools stay admin-only. Results are unverified leads, not a consumer report, and are not for credit, employment, insurance, tenant screening, or any other FCRA purpose. They are not a DPPA motor-vehicle record.

| Piece | Upstream | Version pin | License | How Shamrock runs it |
| --- | --- | --- | --- | --- |
| Maigret | soxoj/maigret | existing worker pin `maigret` in `osint-worker/requirements.txt` | MIT | Separate CLI process (already) |
| WhatsMyName | WebBreacher/WhatsMyName commit `abcb19d6809f0e963e353819c571133b45b6a106` | `WMN_DATA_COMMIT` in `osint-worker/Dockerfile` | CC BY-SA 4.0 (dataset) | Shamrock checker in `osint-worker/identity_sweep.py`. The dataset file is downloaded at image build. We do not copy checker source from another project. Upstream was archived on 9 Nov 2026. The pin stays on that commit and is not moved to a newer file. |
| Holehe | megadose/holehe | `holehe==1.61` | GPL-3.0 | Console script only. `runners.py` does not import `holehe`. |
| PhoneInfoga | sundowndev/phoneinfoga | `2.11.0` with checksums in the worker Dockerfile | GPL-3.0 | `/usr/local/bin/phoneinfoga scan`. Source is not vendored. |
| Ignorant | megadose/ignorant | `ignorant==1.2` | GPL-3.0 | Console script only. `runners.py` does not import `ignorant`. |

## What has to be rebuilt

`docker-compose.yml` and the deploy workflows were not edited. The worker image will not contain PhoneInfoga or the pinned dataset until the OSINT worker image is rebuilt from `osint-worker/Dockerfile` and the `osint-worker` container is recreated.

```bash
docker compose build osint-worker
docker compose up -d osint-worker
```

Until that rebuild, Phone Intel still returns the offline parse and marks PhoneInfoga `unavailable`. WhatsMyName scans fail closed with "dataset not found". Holehe fails closed until the `holehe` script from 1.61 is on the worker PATH. Ignorant fails closed until the `ignorant` script from 1.2 is on the worker PATH.

No new secrets. PhoneInfoga may use a `NUMVERIFY_API_KEY` already present in the worker environment. It does not call or text the number. Ignorant does not text the number.

## WhatsMyName archive

WebBreacher/WhatsMyName was archived on 9 Nov 2026. Shamrock keeps the dataset pinned at commit `abcb19d6809f0e963e353819c571133b45b6a106`. That file is not replaced with a later download.
