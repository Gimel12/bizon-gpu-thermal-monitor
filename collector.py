"""Collect read-only GPU telemetry for the BIZON thermal dashboard."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

APP_DIR = Path(__file__).resolve().parent
SAMPLE_PATH = Path('/run/bizon-gpu-thermals/sample.json')
INTERVAL = 2
PROBE_TIMEOUT = 8


def sample():
    # Trust only the installed application directory when running in isolated mode.
    sys.path.append(str(APP_DIR))
    import gpu_temps
    return gpu_temps.sample()


def monitor():
    worker = None
    partial = SAMPLE_PATH.with_suffix('.tmp')
    while True:
        start = time.monotonic()
        failure = {'ts': time.time(), 'gpus': [], 'error': 'GPU sensor query timed out.'}
        data = failure
        if worker is None or worker.poll() is not None:
            worker = subprocess.Popen([sys.executable, '-I', str(APP_DIR / 'collector.py'), '--once'],
                                      stdout=subprocess.PIPE, text=True, start_new_session=True)
            try:
                output, _ = worker.communicate(timeout=PROBE_TIMEOUT)
                if worker.returncode == 0:
                    data = json.loads(output)
                else:
                    data['error'] = 'GPU sensor worker exited before completing a sample.'
                worker = None
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(worker.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                # Reap on the next cycle. A blocked driver cannot cause a pile-up of workers.
            except ValueError:
                data['error'] = 'GPU sensor worker returned an incomplete sample.'
        with partial.open('w') as stream:
            json.dump(data, stream, separators=(',', ':'), allow_nan=False)
        os.chmod(partial, 0o644)
        os.replace(partial, SAMPLE_PATH)
        time.sleep(max(0, INTERVAL - (time.monotonic() - start)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Print a single sample as JSON')
    if parser.parse_args().once:
        print(json.dumps(sample(), separators=(',', ':'), allow_nan=False))
    else:
        monitor()
