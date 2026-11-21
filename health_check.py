"""
ATLAS V2 - Health Probe Script
Used for Docker HEALTHCHECK and cloud platform probes (Render, Railway, AWS, GCP).
Exits with code 0 on healthy HTTP 200 response, or code 1 on failure.
"""

import sys
import os
import json
import urllib.request
import urllib.error

def check_health(port: int = 8080, timeout: int = 5) -> int:
    port = int(os.environ.get("PORT", port))
    url = f"http://127.0.0.1:{port}/health"

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ATLAS-HealthCheck/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if response.status == 200:
                body = response.read().decode("utf-8")
                data = json.loads(body)
                if data.get("status") == "healthy":
                    print(f"[HEALTH OK] Status: healthy | Uptime: {data.get('uptime_seconds', 0):.1f}s | Mode: {data.get('mode')}")
                    return 0
                else:
                    print(f"[HEALTH UNHEALTHY] Response status not healthy: {data}")
                    return 1
            else:
                print(f"[HEALTH FAILED] HTTP status code: {response.status}")
                return 1
    except urllib.error.URLError as e:
        print(f"[HEALTH ERROR] Could not connect to {url}: {e.reason}")
        return 1
    except Exception as e:
        print(f"[HEALTH ERROR] Unexpected exception: {e}")
        return 1

if __name__ == "__main__":
    sys.exit(check_health())
