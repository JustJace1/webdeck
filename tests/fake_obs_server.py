"""Run the FakeOBS fixture as a standalone server, for manual UI testing.

    python3 tests/fake_obs_server.py 4457
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_obs import FakeOBS                                  # noqa: E402

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 4457
    fake = FakeOBS(port=port)
    print(f"fake OBS on ws://127.0.0.1:{port} (password {fake.password})", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        fake.stop()
