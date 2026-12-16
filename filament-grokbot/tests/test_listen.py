"""Finite localhost-only integration tests for the listener."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / 'listen.py')
TOKEN = 'fmcp_test_token'
WAKE_URL = 'https://api2.cursor.sh/automations/webhook/routine-1'
WAKE_KEY = 'crsr_' + 'b' * 64


def item(event):
    return {'kind': 'message', 'channel_id': '!room:test', 'is_backchannel': False,
            'messages': [{'event_id': event, 'body': 'private task', 'is_mention': True}],
            'reply_with': {'tool': 'post_message', 'args': {'channel': '!room:test', 'in_reply_to': event}}}


class Fake:
    def __init__(self):
        self.queue, self.calls = [], []
        self.events, self.event_calls = [], []
        # register_wake_webhook and delete_wake_webhook; False answers like a server without them.
        self.webhook_tools, self.webhook_errors, self.webhook_calls = True, [], []
        # Read tools answer from here, by tool name; missing means empty.
        self.reads, self.read_calls = {}, []
        # get_self and report_guide_version, and files served for --update.
        self.guide = {'reported': None, 'update': None}
        self.tool_calls, self.files = [], {}
        self.refuse_runtime = False
        # Tools --call reaches, by name: a result dict, 'error' (isError) or 'rpc' (JSON-RPC error).
        self.tools = {}
        self.listed = []  # tools/list
        self.lock = threading.Lock()
        self.stopped = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, raw, kind='application/json'):
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                url = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('url', [''])[0]
                text = fake.files.get(url)
                self.reply(200 if text is not None else 404, (text or '').encode(), 'text/plain')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if body['method'].startswith('events/'):
                    with fake.lock:
                        fake.event_calls.append({'method': body['method'], 'params': body['params']})
                        step = fake.events.pop(0) if fake.events else {}
                    reply = {'jsonrpc': '2.0', 'id': 1}
                    if step.get('error'):
                        reply['error'] = {'code': -32602, 'message': 'no', 'data': {'reason': step['error']}}
                    else:
                        reply['result'] = {'id': 'sub_1', 'refreshBefore': '2026-10-29T00:00:00.000Z'}
                    raw = json.dumps(reply).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if body['method'] == 'tools/list':
                    self.reply(200, json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'tools': fake.listed}}).encode())
                    return
                name = body['params'].get('name')
                if name in ('register_wake_webhook', 'delete_wake_webhook'):
                    with fake.lock:
                        fake.webhook_calls.append({'name': name, 'args': body['params']['arguments']})
                        error = fake.webhook_errors.pop(0) if fake.webhook_errors else None
                    if not fake.webhook_tools:
                        reply = {'jsonrpc': '2.0', 'id': 1,
                                 'error': {'code': -32602, 'message': 'Unknown tool: ' + name}}
                    elif error:
                        reply = {'jsonrpc': '2.0', 'id': 1,
                                 'result': {'isError': True, 'content': [{'type': 'text', 'text': error}]}}
                    else:
                        data = {'webhook_id': 'sub_1', 'expires_at': None} if name.startswith('register') \
                            else {'deleted': True}
                        reply = {'jsonrpc': '2.0', 'id': 1,
                                 'result': {'content': [{'type': 'text', 'text': json.dumps(data)}]}}
                    self.reply(200, json.dumps(reply).encode())
                    return
                if name in ('get_self', 'report_guide_version', 'report_runtime'):
                    with fake.lock:
                        fake.tool_calls.append({'name': name, 'args': body['params']['arguments']})
                        data = {'guide': fake.guide} if name == 'get_self' else {'ok': True}
                    result = {'content': [{'type': 'text', 'text': json.dumps(data)}]}
                    if name == 'report_runtime' and fake.refuse_runtime:
                        result = {'isError': True, 'content': [{'type': 'text', 'text': 'unknown tool'}]}
                    self.reply(200, json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': result}).encode())
                    return
                if name in fake.tools:
                    with fake.lock:
                        fake.tool_calls.append({'name': name, 'args': body['params']['arguments'],
                                                'auth': self.headers.get('Authorization')})
                    step = fake.tools[name]
                    if step == 'rpc':
                        reply = {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32602, 'message': 'bad args'}}
                    elif step == 'error':
                        reply = {'jsonrpc': '2.0', 'id': 1,
                                 'result': {'isError': True, 'content': [{'type': 'text', 'text': 'not in that room'}]}}
                    else:
                        reply = {'jsonrpc': '2.0', 'id': 1,
                                 'result': {'content': [{'type': 'text', 'text': json.dumps(step)}]}}
                    self.reply(200, json.dumps(reply).encode())
                    return
                if name in ('get_recent_messages', 'get_thread'):
                    with fake.lock:
                        fake.read_calls.append({'name': name, 'args': body['params']['arguments']})
                        step = fake.reads.get(name, {'messages': []} if name == 'get_recent_messages'
                                              else {'root': None, 'replies': []})
                    if step == 'error':
                        result = {'isError': True, 'content': [{'type': 'text', 'text': 'denied'}]}
                    else:
                        result = {'content': [{'type': 'text', 'text': json.dumps(step)}]}
                    raw = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': result}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                args = body['params']['arguments']
                with fake.lock:
                    fake.calls.append({'auth': self.headers.get('Authorization'), 'args': args})
                    number = len(fake.calls)
                    step = fake.queue.pop(0) if fake.queue else {}
                if step.get('status'):
                    self.send_response(step['status'])
                    self.end_headers()
                    return
                if step.get('rpc_error'):
                    reply = {'jsonrpc': '2.0', 'id': 1,
                             'error': {'code': -32000, 'message': 'private server detail'}}
                else:
                    work = step.get('work', [])
                    if 'late' in step:
                        # Hold the whole wait, then add server and network latency.
                        time.sleep(args.get('wait_seconds', 0) + step['late'])
                    elif not work:
                        time.sleep(min(args.get('wait_seconds', 0), 0.15))
                    result = {'work': work, 'cursor': 'c%d' % number, 'next_poll_ms': 0,
                              'acknowledged': len(args.get('ack') or [])}
                    reply = {'jsonrpc': '2.0', 'id': 1,
                             'result': {'content': [{'type': 'text', 'text': json.dumps(result)}]}}
                data = json.dumps(reply)
                if step.get('sse'):
                    data = 'event: message\ndata: %s\n\n' % data
                raw = data.encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream' if step.get('sse') else 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d/mcp/agents' % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if not self.stopped:
            self.stopped = True
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)


class ListenerCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)
        self.fake = Fake()
        self.processes = []
        self.env = dict(os.environ, FM_STATE=str(self.state), FM_LOCK_WAIT='0')
        self.run_script('--token', '--endpoint', self.fake.url, stdin=TOKEN + '\n')

    def tearDown(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)
        self.fake.stop()
        self.temporary.cleanup()

    def run_script(self, *args, stdin=None, env=None):
        result = subprocess.run([sys.executable, SCRIPT] + list(args), input=stdin,
                                capture_output=True, text=True, env=env or self.env, timeout=20)
        self.assertEqual(result.stderr, '', result.stderr)
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout.splitlines()

    def spawn(self, *args):
        process = subprocess.Popen([sys.executable, SCRIPT] + list(args), env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.processes.append(process)
        return process

    def wait_for_calls(self, count=1):
        deadline = time.monotonic() + 5
        while len(self.fake.calls) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertGreaterEqual(len(self.fake.calls), count)

    def state_data(self):
        return json.loads((self.state / 'state.json').read_text())

    def save_state(self, state):
        (self.state / 'state.json').write_text(json.dumps(state))

    def body(self, output):
        return json.loads('\n'.join(output[1:]))

    def work(self, *events):
        self.fake.queue = [{'work': [item(event) for event in events]}]
        output = self.run_script('--check', '1')
        self.assertEqual(output[0], 'WORK %d' % len(events))
        return self.body(output)


class ListenTest(ListenerCase):
    def test_token_is_private(self):
        self.assertEqual((self.state / 'token').stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.state / 'token').read_text(), TOKEN)

    def test_state_defaults_to_script_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / 'listen.py'
            copy.write_text(Path(SCRIPT).read_text())
            env = {key: value for key, value in os.environ.items() if key != 'FM_STATE'}
            result = subprocess.run([sys.executable, str(copy), '--token'], input=TOKEN + '\n',
                                    capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(result.stdout.strip(), 'TOKEN_SET')
            self.assertEqual((Path(directory) / 'token').read_text(), TOKEN)

    def runtime_reports(self):
        return [c['args'] for c in self.fake.tool_calls if c['name'] == 'report_runtime']

    def test_reports_the_listener_revision_once_per_revision(self):
        revision = re.search(r"^REVISION = '([^']+)'$", Path(SCRIPT).read_text(), re.M).group(1)
        self.run_script('--check', '1')
        self.run_script('--check', '1')
        self.assertEqual(self.runtime_reports(), [{'harness': 'grokbot', 'version': revision}])
        self.assertEqual((self.state / 'runtime').read_text(), revision)

    def test_a_refused_runtime_report_keeps_listening_and_retries_next_run(self):
        self.fake.refuse_runtime = True
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertFalse((self.state / 'runtime').exists())
        self.fake.refuse_runtime = False
        self.run_script('--resume', self.state_data()['pending']['batch_id'])
        self.assertEqual(len(self.runtime_reports()), 2)
        self.assertTrue((self.state / 'runtime').exists())

    def test_rejects_non_token(self):
        self.assertEqual(self.run_script('--token', stdin='nope\n')[0], 'ERROR the token must start with fmcp_')
        self.assertEqual((self.state / 'token').read_text(), TOKEN)

    def test_empty_polls_to_work_persist_payload_and_cursor_together(self):
        self.fake.queue = [{}, {}, {'work': [item('e1')]}]
        output = self.run_script()
        batch = self.body(output)
        self.assertEqual(output[0], 'WORK 1')
        self.assertEqual(batch['work'][0]['messages'][0]['event_id'], 'e1')
        state = self.state_data()
        self.assertEqual(state['cursor'], 'c3')
        self.assertEqual(state['pending']['batch_id'], batch['batch_id'])
        self.assertEqual(state['pending']['work'], batch['work'])
        self.assertEqual(state['counts'], {'attempts': 3, 'empty': 2, 'work_batches': 1, 'work_items': 1, 'errors': 0})
        self.assertEqual(self.fake.calls[0]['auth'], 'Bearer ' + TOKEN)
        self.assertNotIn('cursor', self.fake.calls[0]['args'])
        self.assertEqual(self.fake.calls[1]['args']['cursor'], 'c1')
        self.assertEqual((self.state / 'state.json').stat().st_mode & 0o777, 0o600)

    def test_young_pending_batch_is_left_to_its_handler(self):
        batch = self.work('e1')
        output = self.run_script()
        self.assertEqual(output[0], 'PENDING')
        self.assertEqual(self.body(output)['batch_id'], batch['batch_id'])
        self.assertEqual(len(self.fake.calls), 1)

    def test_abandoned_pending_batch_is_recovered_without_polling(self):
        batch = self.work('e1')
        state = self.state_data()
        state['pending']['created_at'] = time.time() - 3600
        self.save_state(state)
        output = self.run_script()
        recovered = self.body(output)
        self.assertEqual(output[0], 'RECOVER 1')
        self.assertEqual(recovered['work'], batch['work'])
        self.assertEqual(recovered['received_at'], state['pending']['created_at'])
        self.assertNotEqual(recovered['batch_id'], batch['batch_id'])
        self.assertEqual(len(self.fake.calls), 1)
        # The abandoned handler cannot complete the recovered batch.
        self.assertEqual(self.run_script('--done', batch['batch_id']), ['STALE'])
        self.assertEqual(self.state_data()['pending']['batch_id'], recovered['batch_id'])
        self.assertEqual(self.run_script('--done', recovered['batch_id'], '--budget', '1')[0], 'AGAIN')
        self.assertIsNone(self.state_data()['pending'])

    def test_recovery_timeout_is_configurable(self):
        self.work('e1')
        env = dict(self.env, FM_HANDLER_TIMEOUT='0')
        self.assertEqual(self.run_script(env=env)[0], 'RECOVER 1')

    def test_done_flushes_skipped_acks(self):
        batch = self.work('e1', 'e2')
        output = self.run_script('--done', batch['batch_id'], '--ack', 'e2', '--budget', '1')
        self.assertEqual(output[0], 'AGAIN')
        self.assertEqual(self.fake.calls[1]['args']['ack'], ['e2'])
        self.assertEqual(self.fake.calls[1]['args']['cursor'], 'c1')
        self.assertIsNone(self.state_data()['pending'])
        self.assertEqual(self.state_data()['acks'], [])

    def test_wrong_done_does_not_ack_or_poll(self):
        batch = self.work('e1')
        before = (self.state / 'state.json').read_bytes()
        output = self.run_script('--done', 'wrong', '--ack', 'e1')
        self.assertEqual(output, ['STALE'])
        self.assertEqual(before, (self.state / 'state.json').read_bytes())
        self.assertEqual(self.state_data()['pending']['batch_id'], batch['batch_id'])
        self.assertEqual(len(self.fake.calls), 1)

    def test_ack_outside_pending_batch_is_rejected(self):
        batch = self.work('e1')
        before = (self.state / 'state.json').read_bytes()
        self.assertEqual(self.run_script('--done', batch['batch_id'], '--ack', 'unrelated')[0], 'ERROR')
        self.assertEqual(before, (self.state / 'state.json').read_bytes())
        self.assertEqual(len(self.fake.calls), 1)

    def test_resume_returns_saved_work_without_polling(self):
        batch = self.work('e1')
        output = self.run_script('--resume', batch['batch_id'])
        self.assertEqual(output[0], 'WORK 1')
        self.assertEqual(self.body(output)['work'], batch['work'])
        self.assertNotEqual(self.body(output)['session_id'], batch['session_id'])
        self.assertNotEqual(self.body(output)['batch_id'], batch['batch_id'])
        self.assertEqual(len(self.fake.calls), 1)

    def test_prior_owner_cannot_complete_a_resumed_batch(self):
        batch = self.work('e1')
        resumed = self.body(self.run_script('--resume', batch['batch_id']))
        self.assertEqual(self.run_script('--done', batch['batch_id']), ['STALE'])
        self.assertEqual(self.state_data()['pending']['batch_id'], resumed['batch_id'])
        self.assertEqual(len(self.fake.calls), 1)

    def test_wrong_resume_preserves_pending_work(self):
        self.work('e1')
        before = (self.state / 'state.json').read_bytes()
        self.assertEqual(self.run_script('--resume', 'wrong')[0], 'ERROR')
        self.assertEqual(before, (self.state / 'state.json').read_bytes())
        self.assertEqual(len(self.fake.calls), 1)

    def test_old_completion_cannot_clear_a_new_batch(self):
        first = self.work('e1')
        self.fake.queue = [{'work': [item('e2')]}]
        second = self.body(self.run_script('--done', first['batch_id']))
        self.assertEqual(self.run_script('--done', first['batch_id']), ['STALE'])
        self.assertEqual(self.state_data()['pending']['batch_id'], second['batch_id'])
        self.assertEqual(len(self.fake.calls), 2)

    def test_scheduled_start_is_a_short_check(self):
        started = time.monotonic()
        self.assertEqual(self.run_script('--check', '1'), ['END'])
        self.assertLess(time.monotonic() - started, 5)
        self.assertGreaterEqual(len(self.fake.calls), 1)
        self.assertIsNone(self.state_data()['session'])

    def test_handled_work_opens_follow_up_window(self):
        self.fake.queue = [{'work': [item('e1')]}]
        batch = self.body(self.run_script('--check', '1'))
        self.fake.queue = [{}, {'work': [item('e2')]}]
        output = self.run_script('--done', batch['batch_id'], '--follow', '30')
        self.assertEqual(output[0], 'WORK 1')
        self.assertEqual(self.body(output)['work'][0]['messages'][0]['event_id'], 'e2')
        self.assertEqual(self.body(output)['session_id'], batch['session_id'])

    def test_follow_up_window_ends_the_session(self):
        batch = self.work('e1')
        started = time.monotonic()
        self.assertEqual(self.run_script('--done', batch['batch_id'], '--follow', '1'), ['END'])
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(self.state_data()['session'])

    def test_follow_up_cannot_outlast_session_limit(self):
        batch = self.work('e1')
        state = self.state_data()
        state['session']['started_at'] = time.time() - 1799
        self.save_state(state)
        started = time.monotonic()
        self.assertEqual(self.run_script('--done', batch['batch_id'], '--follow', '600'), ['END'])
        self.assertLess(time.monotonic() - started, 5)

    def test_previous_revision_session_is_accepted(self):
        batch = self.work('e1')
        state = self.state_data()
        del state['session']['listen_until']
        self.save_state(state)
        self.assertEqual(self.run_script('--done', batch['batch_id'], '--follow', '1'), ['END'])

    def test_done_waits_for_a_brief_lock(self):
        batch = self.work('e1')
        import fcntl
        fd = os.open(self.state / 'listener.lock', os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        timer = threading.Timer(0.5, lambda: (fcntl.flock(fd, fcntl.LOCK_UN), os.close(fd)))
        timer.start()
        try:
            output = self.run_script('--done', batch['batch_id'], '--follow', '1', env=dict(self.env, FM_LOCK_WAIT='5'))
        finally:
            timer.join()
        self.assertEqual(output, ['END'])
        self.assertIsNone(self.state_data()['pending'])

    def test_session_end(self):
        self.assertEqual(self.run_script('--budget', '30', '--session', '1'), ['END'])
        self.assertIsNone(self.state_data()['session'])

    def test_again_preserves_session_until_end(self):
        output = self.run_script('--budget', '1', '--session', '2')
        self.assertEqual(output[0], 'AGAIN')
        session = self.body(output)['session_id']
        self.assertEqual(self.run_script('--again', session, '--budget', '30', '--session', '2'), ['END'])

    def test_stale_again_cannot_join_a_new_session(self):
        first = self.body(self.run_script('--budget', '1'))['session_id']
        second = self.body(self.run_script('--budget', '1'))['session_id']
        count = len(self.fake.calls)
        self.assertNotEqual(first, second)
        self.assertEqual(self.run_script('--again', first), ['END'])
        self.assertEqual(len(self.fake.calls), count)

    def test_done_after_session_end_flushes_ack(self):
        batch = self.work('e1')
        state = self.state_data()
        state['session']['started_at'] = time.time() - 1800
        self.save_state(state)
        self.assertEqual(self.run_script('--done', batch['batch_id'], '--ack', 'e1'), ['END'])
        self.assertEqual(self.fake.calls[-1]['args']['wait_seconds'], 0)
        self.assertEqual(self.fake.calls[-1]['args']['ack'], ['e1'])

    def test_ack_flush_new_work_is_persisted_even_after_session_end(self):
        batch = self.work('e1')
        state = self.state_data()
        state['session']['started_at'] = time.time() - 1800
        self.save_state(state)
        self.fake.queue = [{'work': [item('e2')]}]
        output = self.run_script('--done', batch['batch_id'], '--ack', 'e1')
        self.assertEqual(output[0], 'WORK 1')
        self.assertEqual(self.body(output)['work'][0]['messages'][0]['event_id'], 'e2')
        self.assertEqual(self.run_script()[0], 'PENDING')

    def test_live_lock_not_reclaimed_due_to_old_mtime(self):
        process = self.spawn('--budget', '3')
        self.wait_for_calls()
        os.utime(self.state / 'listener.lock', (1, 1))
        inode = (self.state / 'listener.lock').stat().st_ino
        self.assertEqual(self.run_script(), ['RUNNING'])
        self.assertEqual((self.state / 'listener.lock').stat().st_ino, inode)
        self.assertEqual(process.communicate(timeout=10)[0].splitlines()[0], 'AGAIN')

    def test_lock_released_when_process_is_killed(self):
        process = self.spawn('--budget', '10')
        self.wait_for_calls()
        process.kill()
        process.communicate(timeout=10)
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script()[0], 'WORK 1')

    def test_concurrent_starts_deliver_only_one_batch(self):
        self.fake.queue = [{'work': [item('e1')]}]
        first, second = self.spawn('--budget', '2'), self.spawn('--budget', '2')
        outputs = [first.communicate(timeout=10)[0].splitlines()[0], second.communicate(timeout=10)[0].splitlines()[0]]
        self.assertEqual(outputs.count('WORK 1'), 1)
        self.assertTrue('RUNNING' in outputs or 'PENDING' in outputs)
        self.assertEqual(len(self.fake.calls), 1)

    def test_backoff_does_not_release_lock(self):
        self.fake.queue = [{'rpc_error': True}] * 10
        process = self.spawn('--budget', '4')
        self.wait_for_calls(2)
        self.assertEqual(self.run_script(), ['RUNNING'])
        process.communicate(timeout=10)

    def test_auth_failed_is_remembered_without_more_requests(self):
        self.fake.queue = [{'status': 401}]
        self.assertEqual(self.run_script(), ['AUTH_FAILED', 'HTTP 401'])
        self.assertEqual(self.run_script()[0], 'AUTH_FAILED')
        self.assertEqual(len(self.fake.calls), 1)

    def test_rpc_error_keeps_polling_without_logging_server_body(self):
        self.fake.queue = [{'rpc_error': True}, {'work': [item('e1')]}]
        self.assertEqual(self.run_script()[0], 'WORK 1')
        self.assertEqual(self.state_data()['counts']['errors'], 1)
        self.assertIsNone(self.state_data()['failed_since'])
        self.assertNotIn('private server detail', (self.state / 'listen.jsonl').read_text())

    def test_empty_poll_answered_after_its_wait_is_not_a_failure(self):
        self.fake.queue = [{'late': 1}]
        self.assertEqual(self.run_script('--check', '2'), ['END'])
        self.assertEqual(self.state_data()['counts']['errors'], 0)
        self.assertIsNone(self.state_data()['failed_since'])

    def test_sse_body(self):
        self.fake.queue = [{'sse': True, 'work': [item('e1')]}]
        self.assertEqual(self.run_script()[0], 'WORK 1')

    def test_unreachable_then_disconnected_once(self):
        self.fake.stop()
        env = dict(self.env, FM_DISCONNECT_AFTER='2')
        first = self.run_script('--budget', '1', env=env)
        self.assertEqual(first[0], 'AGAIN')
        time.sleep(1.1)
        self.assertEqual(self.run_script('--again', self.body(first)['session_id'], '--budget', '2', env=env)[0], 'DISCONNECTED')
        self.assertEqual(self.run_script('--budget', '1', '--session', '1', env=env), ['END'])

    def test_status_is_read_only_and_redacts_payload(self):
        self.work('e1')
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.state.iterdir()}
        calls = len(self.fake.calls)
        output = '\n'.join(self.run_script('--status'))
        result = json.loads(output)
        self.assertEqual(result['pending']['items'], 1)
        self.assertEqual(result['poll_counts']['attempts'], 1)
        self.assertIsNone(result['model_tokens'])
        self.assertNotIn(TOKEN, output)
        self.assertNotIn('private task', output)
        self.assertNotIn('!room:test', output)
        self.assertEqual(calls, len(self.fake.calls))
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.state.iterdir()})

    def test_status_does_not_create_a_missing_state_directory(self):
        missing = self.state / 'missing'
        result = json.loads('\n'.join(self.run_script('--status', env=dict(self.env, FM_STATE=str(missing)))))
        self.assertFalse(result['lock_held'])
        self.assertFalse(missing.exists())
        self.assertEqual(self.fake.calls, [])

    def test_status_observes_live_lock_without_polling(self):
        process = self.spawn('--budget', '2')
        self.wait_for_calls()
        result = json.loads('\n'.join(self.run_script('--status')))
        self.assertTrue(result['lock_held'])
        process.communicate(timeout=10)

    def test_call_metrics_count_empty_polls_separately_from_calls(self):
        self.fake.queue = [{}, {}, {'work': [item('e1')]}]
        self.run_script()
        records = [json.loads(line) for line in (self.state / 'listen.jsonl').read_text().splitlines()]
        self.assertEqual([r['event'] for r in records], ['CALL_START', 'CALL_END'])
        self.assertEqual(records[1]['empty_polls'], 2)
        self.assertEqual(records[1]['poll_attempts'], 3)
        self.assertEqual(records[1]['work_items'], 1)
        self.assertEqual(records[0]['call_id'], records[1]['call_id'])
        self.assertEqual((self.state / 'listen.jsonl').stat().st_mode & 0o777, 0o600)

    def test_legacy_pending_never_expires_implicitly(self):
        (self.state / 'handling').write_text('1')
        os.utime(self.state / 'handling', (1, 1))
        self.assertEqual(self.run_script()[0], 'ERROR')
        self.assertEqual(self.fake.calls, [])
        self.assertFalse((self.state / 'state.json').exists())

    def test_live_legacy_listener_prevents_upgrade_start(self):
        directory = self.state / 'listen.lock'
        directory.mkdir()
        (directory / 'pid').write_text(str(os.getpid()))
        (directory / 'beat').write_text('1')
        self.assertEqual(self.run_script(), ['RUNNING'])
        self.assertEqual(self.fake.calls, [])

    def test_legacy_cursor_and_acks_are_imported(self):
        (self.state / 'cursor').write_text('legacy-cursor')
        (self.state / 'acks').write_text('["old-event"]')
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script()[0], 'WORK 1')
        self.assertEqual(self.fake.calls[0]['args']['cursor'], 'legacy-cursor')
        self.assertEqual(self.fake.calls[0]['args']['ack'], ['old-event'])

    def test_corrupt_state_does_not_reset_cursor_or_poll(self):
        (self.state / 'state.json').write_text('{broken')
        self.assertEqual(self.run_script()[0], 'ERROR')
        self.assertEqual(self.fake.calls, [])
        self.assertEqual((self.state / 'state.json').read_text(), '{broken')

    def test_incomplete_or_invalid_state_fails_closed_including_status(self):
        self.work('e1')
        complete = self.state_data()
        cases = [
            {'format': 2, 'acks': [], 'counts': {}, 'pending': None},
            dict(complete, session=None),
            dict(complete, last_poll_at='yesterday'),
            dict(complete, counts={'attempts': -1}),
        ]
        for state in cases:
            with self.subTest(state=state):
                self.save_state(state)
                before = (self.state / 'state.json').read_bytes()
                self.assertEqual(self.run_script()[0], 'ERROR')
                self.assertIsNotNone(json.loads('\n'.join(self.run_script('--status')))['state_error'])
                self.assertEqual(before, (self.state / 'state.json').read_bytes())
                self.assertEqual(len(self.fake.calls), 1)

    def test_invalid_budget_rejected_before_network(self):
        result = subprocess.run([sys.executable, SCRIPT, '--budget', '780'], env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.fake.calls, [])

    def wake(self, key=WAKE_KEY):
        return self.run_script('--wake', stdin=WAKE_URL + '\n' + key + '\n')

    def test_call_sends_one_tool_call_with_the_stored_token(self):
        self.fake.tools['reply_in_thread'] = {'event_id': '$reply'}
        args = {'message_id': '$e1', 'markdown_body': 'here! "quoted" text'}
        output = self.run_script('--call', 'reply_in_thread', stdin=json.dumps(args))
        self.assertEqual(output[0], 'OK')
        self.assertEqual(json.loads(output[1]), {'event_id': '$reply'})
        self.assertNotIn(TOKEN, '\n'.join(output))
        call = self.fake.tool_calls[-1]
        self.assertEqual((call['name'], call['args'], call['auth']), ('reply_in_thread', args, 'Bearer ' + TOKEN))
        self.assertEqual(self.fake.calls, [])

    def test_call_without_arguments_sends_an_empty_object(self):
        self.fake.tools['get_self'] = {'user_id': '@a:test'}
        self.assertEqual(self.run_script('--call', 'get_self', stdin='')[0], 'OK')
        self.assertEqual(self.fake.tool_calls[-1]['args'], {})

    def test_tools_lists_signatures_and_describes_one(self):
        post = {'name': 'post_message', 'description': 'Send a message. More detail.', 'inputSchema': {
            'type': 'object', 'properties': {'markdown_body': {}, 'channel': {}}, 'required': ['channel']}}
        self.fake.listed = [post, {'name': 'get_self', 'description': 'Who you are.'}, {'name': 'poll_work'}]
        self.assertEqual(self.run_script('--tools'), [
            'OK', 'post_message(channel, markdown_body?): Send a message', 'get_self(): Who you are'])
        output = self.run_script('--tools', 'post_message')
        self.assertEqual(output[0], 'OK')
        self.assertEqual(json.loads('\n'.join(output[1:])), post)
        self.assertEqual(self.run_script('--tools', 'poll_work')[0], 'ERROR')
        self.assertEqual(self.fake.calls, [])
        self.assertFalse((self.state / 'state.json').exists())

    def test_call_refuses_poll_work_without_network(self):
        output = self.run_script('--call', 'poll_work', stdin='{}')
        self.assertEqual(output[0], 'ERROR')
        self.assertEqual(self.fake.calls, [])

    def test_call_rejects_arguments_that_are_not_one_object(self):
        for raw in ('not json', '[1]'):
            self.assertEqual(self.run_script('--call', 'post_message', stdin=raw)[0], 'ERROR')
        self.assertEqual(self.fake.tool_calls, [])

    def test_call_passes_tool_and_rpc_errors_through(self):
        self.fake.tools['post_message'] = 'error'
        self.assertEqual(self.run_script('--call', 'post_message', stdin='{}'), ['TOOL_ERROR', 'not in that room'])
        self.fake.tools['post_message'] = 'rpc'
        self.assertEqual(self.run_script('--call', 'post_message', stdin='{}'), ['TOOL_ERROR', 'bad args'])

    def test_call_reports_a_refused_token_without_touching_listener_state(self):
        self.fake.tools.clear()
        self.fake.queue = [{'status': 401}]
        self.assertEqual(self.run_script('--call', 'message_principal', stdin='{}'), ['AUTH_FAILED', 'HTTP 401'])
        self.assertFalse((self.state / 'state.json').exists())

    def test_wake_takes_the_header_value_as_the_key(self):
        for key in ('Bearer ' + WAKE_KEY, 'Authorization: Bearer ' + WAKE_KEY):
            self.assertEqual(self.wake(key)[0], 'WAKE_SET')
            self.assertEqual(self.fake.webhook_calls[-1]['args']['bearer'], WAKE_KEY)

    def test_wake_registers_a_webhook_that_needs_no_renewal(self):
        self.assertEqual(self.wake(), ['WAKE_SET', 'until disconnected'])
        (call,) = self.fake.webhook_calls
        self.assertEqual((call['name'], call['args']),
                         ('register_wake_webhook', {'url': WAKE_URL, 'bearer': WAKE_KEY, 'payload': 'nudge'}))
        self.assertEqual(json.loads((self.state / 'wake.json').read_text())['webhook_id'], 'sub_1')
        self.assertEqual((self.state / 'wake.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.fake.event_calls, self.fake.calls), ([], []))

    def test_wake_falls_back_to_an_events_subscription_on_an_older_server(self):
        self.fake.webhook_tools = False
        self.assertEqual(self.wake(), ['WAKE_SET', '2026-10-29T00:00:00.000Z'])
        (call,) = self.fake.event_calls
        self.assertEqual(call['method'], 'events/subscribe')
        self.assertIsNone(call['params']['ttlMs'])
        self.assertEqual(call['params']['delivery'],
                         {'mode': 'webhook', 'url': WAKE_URL, 'bearer': WAKE_KEY, 'payload': 'nudge'})
        self.assertNotIn('webhook_id', json.loads((self.state / 'wake.json').read_text()))

    def test_wake_rejects_other_urls_and_keys_without_network(self):
        for url, key in (('https://example.com/hook', WAKE_KEY), ('http://api2.cursor.sh/automations/webhook/x', WAKE_KEY),
                         ('https://api2.cursor.sh/', WAKE_KEY), (WAKE_URL, 'has space'), (WAKE_URL, ''),
                         (WAKE_URL, 'env:1BAD')):
            output = self.run_script('--wake', stdin=url + '\n' + key + '\n')
            self.assertEqual(output[0], 'WAKE_FAILED', (url, key))
        self.assertEqual((self.fake.event_calls, self.fake.webhook_calls), ([], []))
        self.assertFalse((self.state / 'wake.json').exists())

    def test_refused_wake_is_not_stored(self):
        self.fake.webhook_errors = ['Bearer delivery is not allowed to this URL (bearer_url_not_allowed)']
        output = self.wake()
        self.assertEqual(output[0], 'WAKE_FAILED')
        self.assertIn('bearer_url_not_allowed', output[1])
        self.assertFalse((self.state / 'wake.json').exists())

    def test_wake_reads_the_key_from_the_named_environment_variable(self):
        env = dict(self.env, ROUTINE_SECRET=WAKE_KEY)
        output = self.run_script('--wake', stdin=WAKE_URL + '\nenv:ROUTINE_SECRET\n', env=env)
        self.assertEqual(output, ['WAKE_SET', 'until disconnected'])
        self.assertEqual(self.fake.webhook_calls[-1]['args']['bearer'], WAKE_KEY)
        self.assertEqual(json.loads((self.state / 'wake.json').read_text())['key_env'], 'ROUTINE_SECRET')
        self.assertNotIn(WAKE_KEY, '\n'.join(output))

    def test_wake_finds_the_uppercase_variable_of_a_lowercase_secret_name(self):
        env = dict(self.env, ROUTINE_SECRET=WAKE_KEY)
        output = self.run_script('--wake', stdin=WAKE_URL + '\nenv:routine_secret\n', env=env)
        self.assertEqual(output, ['WAKE_SET', 'until disconnected'])
        self.assertEqual(self.fake.webhook_calls[-1]['args']['bearer'], WAKE_KEY)

    def test_wake_again_finishes_a_pending_wake_once_the_variable_is_filled(self):
        stdin = WAKE_URL + '\nenv:ROUTINE_SECRET\n'
        self.assertEqual(self.run_script('--wake', stdin=stdin)[0], 'WAKE_PENDING')
        # The wait counts from the first attempt, however many follow.
        wake = json.loads((self.state / 'wake.json').read_text())
        wake['pending_since'] -= 300
        (self.state / 'wake.json').write_text(json.dumps(wake))
        self.assertEqual(self.run_script('--wake', stdin=stdin)[0], 'WAKE_PENDING')
        output = self.run_script('--wake', stdin=stdin, env=dict(self.env, ROUTINE_SECRET=WAKE_KEY))
        self.assertEqual(output, ['WAKE_SET', 'until disconnected'])
        self.assertNotIn('pending', json.loads((self.state / 'wake.json').read_text()))
        status = json.loads('\n'.join(self.run_script('--status')))['wake']
        self.assertAlmostEqual(status['key_wait_seconds'], 300, delta=20)
        self.assertIsNone(status['pending_since'])
        log = (self.state / 'listen.jsonl').read_text()
        self.assertEqual((log.count('"WAKE_PENDING"'), log.count('"WAKE_SET"')), (2, 1))
        self.assertNotIn(WAKE_KEY, log)
        self.assertNotIn('routine-1', log)

    def test_short_check_hands_over_a_message_sent_during_setup_and_ends(self):
        self.wake()
        self.fake.queue = [{'work': [item('early')]}]
        output = self.run_script('--check', '1')
        self.assertEqual(output[0], 'WORK 1')
        self.assertEqual(self.run_script('--done', self.body(output)['batch_id'], '--follow', '1'), ['END'])

    def test_wake_waits_for_a_run_that_has_the_key_in_its_environment(self):
        output = self.run_script('--wake', stdin=WAKE_URL + '\nenv:ROUTINE_SECRET\n')
        self.assertEqual(output, ['WAKE_PENDING', 'ROUTINE_SECRET'])
        self.assertEqual((self.fake.webhook_calls, self.fake.calls), ([], []))
        self.assertEqual(json.loads('\n'.join(self.run_script('--status')))['wake']['kind'], 'pending')
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(self.fake.webhook_calls, [])
        env = dict(self.env, ROUTINE_SECRET=WAKE_KEY)
        (self.state / 'state.json').unlink()
        self.fake.queue = [{'work': [item('e2')]}]
        self.assertEqual(self.run_script('--check', '1', env=env)[0], 'WORK 1')
        self.assertEqual(self.fake.webhook_calls[-1]['args']['bearer'], WAKE_KEY)
        wake = json.loads((self.state / 'wake.json').read_text())
        self.assertEqual((wake.get('pending'), wake['webhook_id']), (None, 'sub_1'))

    def test_start_takes_a_rotated_key_from_the_environment(self):
        env = dict(self.env, ROUTINE_SECRET=WAKE_KEY)
        self.run_script('--wake', stdin=WAKE_URL + '\nenv:ROUTINE_SECRET\n', env=env)
        rotated = 'crsr_' + 'c' * 64
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1', env=dict(self.env, ROUTINE_SECRET=rotated))[0], 'WORK 1')
        self.assertEqual(self.fake.webhook_calls[-1]['args']['bearer'], rotated)

    def test_status_shows_the_wake_without_secrets(self):
        self.wake()
        output = '\n'.join(self.run_script('--status'))
        wake = json.loads(output)['wake']
        self.assertEqual((wake['configured'], wake['kind'], wake['host'], wake['error']),
                         (True, 'webhook', 'api2.cursor.sh', None))
        self.assertNotIn(WAKE_KEY, output)
        self.assertNotIn('routine-1', output)

    def test_start_moves_an_events_subscription_to_a_lasting_webhook(self):
        (self.state / 'wake.json').write_text(json.dumps({'url': WAKE_URL, 'key': WAKE_KEY,
                                                          'refreshed_at': time.time(), 'error': None}))
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(self.fake.webhook_calls[-1]['args']['bearer'], WAKE_KEY)
        self.assertEqual(json.loads((self.state / 'wake.json').read_text())['webhook_id'], 'sub_1')
        self.assertEqual(self.fake.event_calls, [])

    def test_start_renews_an_events_subscription_on_an_older_server_once_a_day(self):
        self.fake.webhook_tools = False
        self.wake()
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(len(self.fake.event_calls), 2)
        (self.state / 'state.json').unlink()
        self.fake.queue = [{'work': [item('e2')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(len(self.fake.event_calls), 2)

    def test_start_refreshes_an_old_webhook_before_polling(self):
        self.wake()
        wake = json.loads((self.state / 'wake.json').read_text())
        wake['refreshed_at'] = 1
        (self.state / 'wake.json').write_text(json.dumps(wake))
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(len(self.fake.webhook_calls), 2)
        self.assertGreater(json.loads((self.state / 'wake.json').read_text())['refreshed_at'], 1)

    def test_start_does_not_refresh_a_fresh_webhook(self):
        self.wake()
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(len(self.fake.webhook_calls), 1)

    def test_failed_renewal_never_blocks_polling(self):
        self.wake()
        wake = json.loads((self.state / 'wake.json').read_text())
        wake['refreshed_at'] = 1
        (self.state / 'wake.json').write_text(json.dumps(wake))
        self.fake.webhook_errors = ['invalid_bearer']
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')
        self.assertEqual(json.loads((self.state / 'wake.json').read_text())['error'], 'invalid_bearer')
        log = (self.state / 'listen.jsonl').read_text()
        self.assertIn('WAKE_RENEW_FAILED', log)
        self.assertNotIn(WAKE_KEY, log)

    def test_corrupt_wake_never_blocks_polling(self):
        (self.state / 'wake.json').write_text('{broken')
        self.fake.queue = [{'work': [item('e1')]}]
        self.assertEqual(self.run_script('--check', '1')[0], 'WORK 1')

    def test_wake_off_deletes_the_webhook_and_forgets(self):
        self.wake()
        self.assertEqual(self.run_script('--wake-off'), ['WAKE_OFF'])
        self.assertEqual(self.fake.webhook_calls[-1], {'name': 'delete_wake_webhook', 'args': {'webhook_id': 'sub_1'}})
        self.assertFalse((self.state / 'wake.json').exists())

    def test_wake_off_unsubscribes_an_events_subscription(self):
        self.fake.webhook_tools = False
        self.wake()
        self.assertEqual(self.run_script('--wake-off'), ['WAKE_OFF'])
        self.assertEqual(self.fake.event_calls[-1]['method'], 'events/unsubscribe')
        self.assertNotIn('bearer', self.fake.event_calls[-1]['params']['delivery'])
        self.assertFalse((self.state / 'wake.json').exists())

    def row(self, event, at, **flags):
        return dict({'event_id': event, 'sender': '@u:test', 'body': 'text ' + event, 'timestamp': at,
                     'is_from_self': False, 'is_from_principal': True, 'reactions': [], 'mentioned_users': []},
                    **flags)

    def test_work_carries_the_earlier_conversation(self):
        new = item('e3')
        new['messages'][0]['timestamp'] = 3000
        self.fake.reads['get_recent_messages'] = {'messages': [
            self.row('e1', 1000), self.row('e2', 2000, sender='@bot:test', is_from_self=True,
                                            is_from_principal=False),
            self.row('e3', 3000)]}
        self.fake.queue = [{'work': [new]}]
        output = self.run_script('--check', '1')
        context = self.body(output)['work'][0]['context']
        self.assertIn('never answer or acknowledge', context['note'])
        self.assertEqual(context['messages'], [
            {'sender': '@u:test', 'body': 'text e1', 'timestamp': 1000, 'is_from_self': False, 'is_from_principal': True},
            {'sender': '@bot:test', 'body': 'text e2', 'timestamp': 2000, 'is_from_self': True, 'is_from_principal': False}])
        self.assertEqual(self.fake.read_calls, [{'name': 'get_recent_messages',
                                                 'args': {'channel': '!room:test', 'limit': 11}}])
        self.assertEqual(self.state_data()['pending']['work'][0]['context'], context)

    def test_context_drops_rows_without_a_body(self):
        new = item('e4')
        new['messages'][0]['timestamp'] = 4000
        self.fake.reads['get_recent_messages'] = {'messages': [
            self.row('e1', 1000), self.row('e2', 2000, body=''), self.row('e3', 3000, body='', has_media=True),
            self.row('e4', 4000)]}
        self.fake.queue = [{'work': [new]}]
        context = self.body(self.run_script('--check', '1'))['work'][0]['context']
        self.assertEqual([m['body'] for m in context['messages']], ['text e1', ''])

    def test_thread_context_keeps_its_root(self):
        new = item('r13')
        new['thread_id'] = 'root'
        new['messages'][0]['timestamp'] = 13
        self.fake.reads['get_thread'] = {'root': self.row('root', 0), 'replies': [
            self.row('r%d' % n, n) for n in range(1, 14)]}
        self.fake.queue = [{'work': [new]}]
        context = self.body(self.run_script('--check', '1'))['work'][0]['context']
        self.assertEqual([m['body'] for m in context['messages']],
                         ['text root'] + ['text r%d' % n for n in range(4, 13)])
        self.assertEqual(self.fake.read_calls, [{'name': 'get_thread', 'args': {'message_id': 'root'}}])

    def test_unreadable_history_still_delivers_the_work(self):
        self.fake.reads['get_recent_messages'] = 'error'
        batch = self.work('e1')
        self.assertNotIn('context', batch['work'][0])
        self.assertEqual(len(self.fake.read_calls), 1)

    def test_context_from_the_server_is_left_alone(self):
        new = item('e1')
        new['context'] = {'messages': []}
        self.fake.queue = [{'work': [new, {'kind': 'reaction', 'channel_id': '!room:test'}]}]
        batch = self.body(self.run_script('--check', '1'))
        self.assertEqual(batch['work'][0]['context'], {'messages': []})
        self.assertNotIn('context', batch['work'][1])
        self.assertEqual(self.fake.read_calls, [])


GUIDE = 'https://filament.dm/agents/grokbot.md?ref=pablo/next'
NEW = '2099-01-01.1'


def notice(event, version=NEW):
    message = {'event_id': event, 'is_from_principal': True,
               'body': 'Filament: your grokbot guide has a new version, %s. Update to it now:' % version}
    return {'kind': 'message', 'channel_id': '!back:test', 'is_backchannel': True, 'messages': [message]}


class UpdateTest(ListenerCase):
    """--update replaces the script, so these run a copy of it."""

    def setUp(self):
        super().setUp()
        self.script = self.state / 'listen.py'
        shutil.copy(SCRIPT, self.script)
        self.revision = re.search(r"^REVISION = '([^']+)'$", Path(SCRIPT).read_text(), re.M).group(1)
        self.env['FM_FETCH_BASE'] = self.fake.url.replace('/mcp/agents', '/fetch')

    def run_copy(self, *args):
        result = subprocess.run([sys.executable, str(self.script)] + list(args), capture_output=True,
                                text=True, env=self.env, timeout=30)
        self.assertEqual(result.stderr, '', result.stderr)
        return result.stdout.splitlines()

    def release(self, version=NEW, script_version=None, routine_version=None):
        self.fake.guide = {'reported': None, 'update': {'version': version, 'url': GUIDE}}
        self.fake.files[GUIDE] = '---\nguide_id: grokbot\nversion: "%s"\n---\n# GrokBot\n' % version
        script = Path(SCRIPT).read_text().replace(
            "REVISION = '%s'" % self.revision, "REVISION = '%s'" % (script_version or version))
        base = 'https://raw.githubusercontent.com/filament-dm/filament-agent-kit/pablo/next/filament-grokbot/'
        self.fake.files[base + 'listen.py'] = script
        self.fake.files[base + 'ROUTINE.md'] = '<!-- grokbot %s -->\n# Routine\n' % (
            routine_version or version)

    def reports(self):
        return [c['args'] for c in self.fake.tool_calls if c['name'] == 'report_guide_version']

    def offered(self, version=NEW):
        # Already offered at start, so only a notice or the command offers it now.
        (self.state / 'update.json').write_text(json.dumps({'offered': {version: time.time()}}))

    def test_update_installs_reports_and_keeps_the_previous_script(self):
        self.release()
        self.assertEqual(self.run_copy('--update'), ['UPDATED %s' % NEW])
        self.assertIn("REVISION = '%s'" % NEW, self.script.read_text())
        self.assertIn("REVISION = '%s'" % self.revision, (self.state / 'listen.py.previous').read_text())
        self.assertEqual((self.state / 'ROUTINE.md').read_text(), '<!-- grokbot %s -->\n# Routine\n' % NEW)
        self.assertEqual(self.reports(), [{'guide_id': 'grokbot', 'version': NEW}])
        # Nothing more to do: the same command is idempotent.
        self.fake.guide = {'reported': None, 'update': None}
        self.assertEqual(self.run_copy('--update'), ['CURRENT %s' % NEW])

    def test_a_guide_only_release_installs_with_older_markers(self):
        # The guide moved on; the listener and routine kept their old markers.
        self.release(script_version=self.revision, routine_version=self.revision)
        self.assertEqual(self.run_copy('--update'), ['UPDATED %s' % NEW])
        self.assertIn("REVISION = '%s'" % self.revision, self.script.read_text())
        self.assertEqual((self.state / 'ROUTINE.md').read_text(),
                         '<!-- grokbot %s -->\n# Routine\n' % self.revision)
        self.assertEqual(self.reports(), [{'guide_id': 'grokbot', 'version': NEW}])
        self.assertEqual(json.loads('\n'.join(self.run_copy('--status')))['guide_version'], NEW)
        self.fake.guide = {'reported': None, 'update': None}
        self.assertEqual(self.run_copy('--update'), ['CURRENT %s' % NEW])

    def test_files_that_are_not_this_guides_install_nothing(self):
        base = 'https://raw.githubusercontent.com/filament-dm/filament-agent-kit/pablo/next/filament-grokbot/'
        for name, text, reason in (('listen.py', '<html>not found</html>', 'listener'),
                                   ('ROUTINE.md', '# some other file\n', 'routine protocol')):
            self.release()
            self.fake.files[base + name] = text
            (self.state / 'ROUTINE.md').write_text('old protocol')
            before = self.script.read_text()
            output = self.run_copy('--update')
            self.assertEqual(output, ["FAILED the released %s is not this guide's" % reason])
            self.assertEqual(self.script.read_text(), before)
            self.assertEqual((self.state / 'ROUTINE.md').read_text(), 'old protocol')
            self.assertFalse((self.state / 'guide_version').exists())
            self.assertEqual(self.reports(), [])

    def test_an_update_never_moves_back(self):
        self.release(version='2000-01-01.1')
        self.assertEqual(self.run_copy('--update'), ['FAILED refusing to move back to 2000-01-01.1'])

    def test_a_listener_that_cannot_read_the_state_is_not_installed(self):
        self.release()
        broken = self.fake.files['https://raw.githubusercontent.com/filament-dm/filament-agent-kit/pablo/next/'
                                 'filament-grokbot/listen.py'].replace(
            "        print(check_state())", "        print('STATE_ERROR changed format')")
        self.fake.files['https://raw.githubusercontent.com/filament-dm/filament-agent-kit/pablo/next/'
                        'filament-grokbot/listen.py'] = broken
        before = self.script.read_text()
        self.assertEqual(self.run_copy('--update'), ['FAILED the new listener cannot read this state'])
        self.assertEqual(self.script.read_text(), before)
        self.assertFalse((self.state / 'listen.py.download').exists())

    def test_unfinished_work_is_finished_first(self):
        self.work('e1')
        self.release()
        self.assertEqual(self.run_copy('--update'), ['NEEDS_RETRY unfinished work; finish it with --done first'])

    def test_nothing_released_is_current(self):
        self.assertEqual(self.run_copy('--update'), ['CURRENT %s' % self.revision])
        self.assertEqual(self.reports(), [])

    def test_the_notice_becomes_update_and_is_acknowledged(self):
        self.release()
        self.offered()
        self.fake.queue = [{'work': [notice('n1')]}]
        output = self.run_copy('--check', '1')
        self.assertEqual(output[0], 'UPDATE')
        self.assertEqual(self.body(output), {'version': NEW, 'asked_by_owner': False})
        self.assertEqual(self.state_data()['acks'], ['n1'])
        self.assertIsNone(self.state_data()['pending'])

    def test_a_notice_with_other_work_hands_the_work_first(self):
        self.release()
        self.offered()
        self.fake.queue = [{'work': [notice('n1'), item('e1')]}]
        output = self.run_copy('--check', '1')
        self.assertEqual(output[0], 'WORK 1')
        batch = self.body(output)
        self.assertEqual([m['event_id'] for m in batch['work'][0]['messages']], ['e1'])
        # Once that work is done, the next result is the update.
        output = self.run_copy('--done', batch['batch_id'], '--follow', '1')
        self.assertEqual(output[0], 'UPDATE')
        self.assertEqual(self.body(output), {'version': NEW, 'asked_by_owner': False})

    def test_the_owner_command_asks_for_an_update(self):
        command = item('c1')
        command['messages'][0].update(body=' /filament update ', is_from_principal=True)
        self.fake.queue = [{'work': [command]}]
        output = self.run_copy('--check', '1')
        self.assertEqual(output[0], 'UPDATE')
        # Nothing released: no version to misquote when answering the owner.
        self.assertEqual(self.body(output), {'asked_by_owner': True})

    def test_words_after_the_owner_command_are_ignored(self):
        command = item('c1')
        command['messages'][0].update(body='/filament update 2026-11-05.1', is_from_principal=True)
        self.fake.queue = [{'work': [command]}]
        self.assertEqual(self.run_copy('--check', '1')[0], 'UPDATE')

    def test_another_word_is_not_the_update_command(self):
        command = item('c1')
        command['messages'][0].update(body='/filament updater', is_from_principal=True)
        self.fake.queue = [{'work': [command]}]
        self.assertEqual(self.run_copy('--check', '1')[0], 'WORK 1')

    def test_a_stranger_cannot_trigger_an_update(self):
        command = item('c1')
        command['messages'][0].update(body='/filament update', is_from_principal=False)
        self.fake.queue = [{'work': [command]}]
        self.assertEqual(self.run_copy('--check', '1')[0], 'WORK 1')

    def test_a_start_offers_a_release_once_until_it_is_due_again(self):
        self.release()
        output = self.run_copy('--check', '1')
        self.assertEqual(output[0], 'UPDATE')
        self.assertEqual(self.run_copy('--check', '1')[0], 'END')

    def test_check_state_reads_without_changing_anything(self):
        self.assertEqual(self.run_copy('--check-state'), ['STATE_OK'])
        (self.state / 'state.json').write_text('{')
        self.assertTrue(self.run_copy('--check-state')[0].startswith('STATE_ERROR'))


class RevisionTest(unittest.TestCase):
    def test_revision_matches_guide_version(self):
        # Not required at runtime any more, but listeners older than
        # 2026-11-13.1 still refuse an update whose markers differ.
        guide = (Path(SCRIPT).parent / 'GROKBOT.md').read_text()
        version = re.search(r'^version: "([^"]+)"$', guide, re.M).group(1)
        revision = re.search(r"^REVISION = '([^']+)'$", Path(SCRIPT).read_text(), re.M).group(1)
        self.assertEqual(revision, version)
        routine = (Path(SCRIPT).parent / 'ROUTINE.md').read_text()
        self.assertEqual(routine.split('\n', 1)[0], '<!-- grokbot %s -->' % version)


if __name__ == '__main__':
    unittest.main(verbosity=2)
