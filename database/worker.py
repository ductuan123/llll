#!/usr/bin/env python3
# Worker cho GitHub Actions — kết nối ra Bot Master, nhận job và chạy lệnh.
# Không cần mở port, không cần SSH vào runner.

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass


def log(*parts):
    print(time.strftime('%H:%M:%S'), *parts, flush=True)


def http_post(base_url, path, payload, token, timeout=15):
    url = base_url.rstrip('/') + path
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=data,
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'X-Worker-Token': token,
            'User-Agent': 'zzentra-worker/1.0',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read().decode('utf-8', errors='ignore')
            try:
                return json.loads(body)
            except Exception:
                return {'ok': False, 'error': f'bad response: {body[:200]}'}
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode('utf-8', errors='ignore')
        except Exception:
            body = ''
        return {'ok': False, 'error': f'HTTP {e.code}: {body[:200]}'}
    except Exception as e:
        return {'ok': False, 'error': str(e)}


def kill_process(proc):
    if proc is None:
        return
    try:
        if os.name != 'nt':
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_job(job, workdir, master_url, token, worker_id):
    command = str(job.get('command') or '')
    attack_time = float(job.get('attack_time') or 60)
    job_id = str(job.get('job_id') or '')
    started = time.time()

    kwargs = {}
    if os.name != 'nt':
        kwargs['start_new_session'] = True
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors='ignore',
            **kwargs,
        )
    except Exception as e:
        return 'error', 1, '', str(e), time.time() - started

    while True:
        rc = proc.poll()
        if rc is not None:
            try:
                stdout, stderr = proc.communicate(timeout=5)
            except Exception:
                stdout, stderr = '', ''
            elapsed = time.time() - started
            # Giống bot local: script chạy >= 2 giây được coi là đã chạy xong,
            # kể cả Node script kết thúc với exit code khác 0.
            if elapsed >= 2:
                status = 'success'
            else:
                status = 'success' if rc == 0 else 'error'
            return status, rc, stdout or '', stderr or '', elapsed

        if time.time() - started > attack_time + 10:
            kill_process(proc)
            try:
                stdout, stderr = proc.communicate(timeout=5)
            except Exception:
                stdout, stderr = '', ''
            return 'timeout', -9, stdout or '', stderr or '', time.time() - started

        hb = http_post(
            master_url, '/worker/heartbeat',
            {'worker_id': worker_id}, token, timeout=5
        )
        if hb.get('ok') and job_id in (hb.get('cancel_job_ids') or []):
            kill_process(proc)
            try:
                stdout, stderr = proc.communicate(timeout=5)
            except Exception:
                stdout, stderr = '', ''
            return 'cancelled', -9, stdout or '', stderr or '', time.time() - started

        time.sleep(1)


def slot_loop(slot_no, master_url, token, worker_id, register_payload, workdir, poll, deadline):
    log(f'[slot {slot_no}] bắt đầu')
    registered = False
    last_heartbeat = 0.0

    while time.time() < deadline:
        now = time.time()

        if not registered or now - last_heartbeat >= 10:
            hb = http_post(master_url, '/worker/heartbeat', register_payload, token)
            if hb.get('ok'):
                registered = True
            else:
                reg = http_post(master_url, '/worker/register', register_payload, token)
                if reg.get('ok'):
                    registered = True
                    log(f'[slot {slot_no}] Đã đăng ký worker')
                else:
                    log(f'[slot {slot_no}] Chưa kết nối được master:',
                        reg.get('error') or hb.get('error'))
            last_heartbeat = now

        pulled = http_post(master_url, '/worker/pull', {'worker_id': worker_id}, token)
        if not pulled.get('ok'):
            if pulled.get('need_register'):
                registered = False
            time.sleep(poll)
            continue

        job = pulled.get('job')
        if not job:
            time.sleep(poll)
            continue

        job_id = job.get('job_id')
        log(f'[slot {slot_no}] Nhận job:', job_id, job.get('method_name'), job.get('url'))
        status, exit_code, stdout, stderr, elapsed = run_job(
            job, workdir, master_url, token, worker_id
        )
        log(f'[slot {slot_no}] Xong job:', job_id, status, f'{elapsed:.1f}s')
        if status != 'success' or exit_code not in (0, None):
            tail = (stderr or stdout or '').strip().splitlines()[-6:]
            if tail:
                log(f'[slot {slot_no}] OUTPUT:', '\n'.join(tail))

        http_post(master_url, '/worker/report', {
            'worker_id': worker_id,
            'job_id': job_id,
            'status': status,
            'exit_code': exit_code,
            'stdout': (stdout or '')[-4000:],
            'stderr': (stderr or '')[-4000:],
            'elapsed': round(elapsed, 2),
        }, token)

    log(f'[slot {slot_no}] hết thời gian')


def main():
    parser = argparse.ArgumentParser(description='Zzentra GitHub Actions worker')
    parser.add_argument('--master-url', default=os.getenv('MASTER_URL', ''))
    parser.add_argument('--token', default=os.getenv('WORKER_TOKEN', ''))
    parser.add_argument('--worker-id', default=os.getenv('WORKER_ID', ''))
    parser.add_argument('--max-slots', type=int, default=int(os.getenv('WORKER_MAX_SLOTS', '1')))
    duration_minutes = os.getenv('WORKER_DURATION_MINUTES', '').strip()
    if duration_minutes:
        try:
            default_duration = float(duration_minutes) * 60
        except ValueError:
            default_duration = float(os.getenv('WORKER_DURATION', '19800'))
    else:
        default_duration = float(os.getenv('WORKER_DURATION', '19800'))
    parser.add_argument('--duration', type=float, default=default_duration)
    parser.add_argument('--workdir', default=os.getenv('WORKER_WORKDIR', 'methods'))
    parser.add_argument('--poll', type=float, default=float(os.getenv('WORKER_POLL', '2')))
    parser.add_argument('--tags', default=os.getenv('WORKER_TAGS', 'all'))
    parser.add_argument('--version', default=os.getenv('WORKER_VERSION', 'gha-1'))
    args = parser.parse_args()

    master_url = args.master_url.rstrip('/')
    token = args.token.strip()
    if not master_url or not token:
        log('Thiếu MASTER_URL hoặc WORKER_TOKEN')
        sys.exit(1)

    worker_id = args.worker_id.strip() or f"{socket.gethostname()}-{os.getpid()}"
    tags = [t.strip() for t in str(args.tags).split(',') if t.strip()]
    workdir = os.path.abspath(args.workdir)
    if not os.path.isdir(workdir):
        log('Không thấy workdir:', workdir)
        sys.exit(1)

    slots = max(1, min(10, int(args.max_slots)))
    register_payload = {
        'worker_id': worker_id,
        'hostname': socket.gethostname(),
        'max_slots': slots,
        'tags': tags,
        'version': args.version,
    }

    log('Worker:', worker_id, '| slots:', slots, '| master:', master_url, '| workdir:', workdir)
    deadline = time.time() + max(60.0, args.duration)

    threads = []
    for slot_no in range(1, slots + 1):
        t = threading.Thread(
            target=slot_loop,
            args=(slot_no, master_url, token, worker_id, register_payload, workdir, args.poll, deadline),
            name=f'worker-slot-{slot_no}',
            daemon=False,
        )
        t.start()
        threads.append(t)

    for t in threads:
        t.join()

    log('Hết thời gian worker, thoát.')


if __name__ == '__main__':
    main()
