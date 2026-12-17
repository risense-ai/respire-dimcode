#!/usr/bin/env python3
"""Isolated hook checks against a real loopback HTTP fixture, never a user Runtime."""
import json
import os
import re
import shutil
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'hooks'))
import respire as hook
from respire_runtime import RuntimeClient, RuntimeError

SECRET = 'sk-' + 'q7xkwm2vbnr8tzc41p9e'
PARENT = '12345678-1234-1234-1234-123456789012'
TARGET = 'abcdefab-cdef-cdef-cdef-abcdefabcdef'
SCOPE = {'account_id': 'fixture-account', 'instance_id': 'fixture-instance', 'generation': 1}

LAUNCHER = r'''
import os, pathlib, runpy, sys
sys.path.insert(0, str(pathlib.Path(os.environ['TEST_HOOK']).parent))
def audit(event, args):
    denied = event in ('subprocess.Popen', 'os.system', 'os.posix_spawn', 'os.exec')
    if event == 'socket.connect':
        denied = args[1] != ('127.0.0.1', int(os.environ['TEST_PORT']))
    if event == 'open' and isinstance(args[0], (str, bytes)):
        denied = str(args[0]).endswith('agent.json')
    if denied:
        pathlib.Path(os.environ['TEST_DENIED']).write_text(event)
        raise SystemExit(91)
sys.addaudithook(audit)
sys.argv = [os.environ['TEST_HOOK'], os.environ['TEST_EVENT']]
runpy.run_path(sys.argv[0], run_name='__main__')
'''


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dimcode-runtime-', dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.case = Path(self.temp.name)
        self.calls = []
        self.health = dict(SCOPE, status='ready', capabilities=['openapi.v1'],
                           store_ready=True, workspace_mode='normal', active_space_id='fixture-space')
        self.entries = {
            PARENT: {'id': PARENT, 'content': 'parent full body', 'title': 'parent',
                     'space_id': 'fixture-space', 'importance': 'important', 'parent_id': None},
            TARGET: {'id': TARGET, 'content': 'target full body', 'title': 'target',
                     'space_id': 'fixture-space', 'importance': 'trivial', 'parent_id': PARENT},
        }
        self.responses = {}
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.handle_request()

            def do_POST(self):
                self.handle_request()

            def do_PATCH(self):
                self.handle_request()

            def do_DELETE(self):
                self.handle_request()

            def handle_request(self):
                route = urlsplit(self.path)
                raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                payload = json.loads(raw) if raw else None
                auth = self.headers.get('Authorization')
                fixture.calls.append((self.command, self.path, payload, auth))
                status, body = 200, {}
                if route.path != '/v1/health' and auth != 'Bearer fixture-bearer':
                    status = 401
                elif (self.command, route.path) in fixture.responses:
                    status, body = fixture.responses[self.command, route.path]
                elif route.path == '/v1/health':
                    body = fixture.health
                elif route.path == '/v1/memories/resolve':
                    prefix = parse_qs(route.query)['prefix'][0]
                    matches = [key for key in fixture.entries if key.startswith(prefix)]
                    if len(matches) == 1:
                        body = {'id': matches[0]}
                    else:
                        status = 409
                elif self.command == 'GET' and route.path.startswith('/v1/memories/'):
                    body = fixture.entries.get(route.path.rsplit('/', 1)[-1])
                    if body is None:
                        status = 404
                elif self.command == 'GET' and route.path == '/v1/memories':
                    body = {'items': list(fixture.entries.values())}
                elif self.command == 'POST' and route.path == '/v1/memories/recall':
                    body = {'hits': [{'memory': {'id': 'cccccccccccccccc', 'title': 'spy',
                                                'content': 'BODY MUST NOT BE INJECTED'}, 'score': 0.9}]}
                elif self.command == 'POST' and route.path == '/v1/memories':
                    body = dict(payload, id=TARGET)
                    fixture.entries[TARGET] = body
                    status = 201
                else:
                    status = 500
                encoded = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)
        profile = self.case / 'profile' / 'runtime'
        profile.mkdir(parents=True)
        (profile / 'endpoint.json').write_text(json.dumps({'url': self.url, 'instance_id': SCOPE['instance_id']}), encoding='utf-8')
        (profile / 'token').write_text('fixture-bearer', encoding='utf-8')
        self.config = self.case / 'config.json'
        self.log = self.case / 'hook.log'
        self.denied = self.case / 'denied'
        self.launcher = self.case / 'launcher.py'
        self.launcher.write_text(LAUNCHER, encoding='utf-8')
        self.env = {key: value for key, value in os.environ.items()
                    if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'PATHEXT', 'TEMP', 'TMP', 'COMSPEC'}}
        self.env.update(RESPITE_CONFIG=str(self.config), RESPITE_LOG=str(self.log),
                        RESPITE_NUDGE_STATE=str(self.case / 'nudge'), RESPITE_TURN_STATE=str(self.case / 'state'),
                        RSRS_DATA_DIR=str(profile.parent), HOME=str(self.case), USERPROFILE=str(self.case),
                        TEST_HOOK=str(ROOT / 'hooks/respire.py'), TEST_PORT=str(self.server.server_port),
                        TEST_DENIED=str(self.denied), PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def call(self, prompt='', event='UserPromptSubmit', session='s1', active=False, config=None, tool_input=None, tool='Shell'):
        self.config.write_text(json.dumps(config or {}), encoding='utf-8')
        payload = {'prompt': prompt, 'session_id': session, 'stop_hook_active': active,
                   'tool_name': tool, 'tool_input': tool_input}
        result = subprocess.run([sys.executable, str(self.launcher)], input=json.dumps(payload),
                                capture_output=True, text=True, encoding='utf-8', timeout=25,
                                cwd=ROOT, env=dict(self.env, TEST_EVENT=event))
        self.assertFalse(self.denied.exists(), 'Hook attempted a forbidden external action')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def command(self, payload=None, method='POST', path='/v1/memories', flags='-sS', token='fixture-bearer'):
        if payload is None:
            payload = {'content': 'durable fixture fact', 'importance': 'important', 'parent_id': PARENT,
                       'expected_scope': dict(SCOPE), 'operation_id': 'fixture-operation'}
        return (f"curl {flags} -X{method} '{self.url}{path}' -H'Authorization: Bearer {token}' "
                + "-H'Content-Type: application/json' -d'" + json.dumps(payload) + "'")

    def guard(self, command, tool='Shell'):
        return hook.on_pre_tool_use({'tool_name': tool, 'tool_input': {'command': command}})

    def assert_denied(self, output):
        self.assertEqual(output['hookSpecificOutput']['permissionDecision'], 'deny')

    def assert_read_only_guard(self):
        self.assertTrue(self.calls, 'Guard must perform authenticated HTTP verification')
        self.assertTrue(all(method == 'GET' for method, _, _, _ in self.calls))
        self.assertTrue(all(auth == 'Bearer fixture-bearer' for _, _, _, auth in self.calls))


class RuntimeHooks(RuntimeFixture):
    def positive_control(self):
        before = len(self.calls)
        output = self.call('Runtime envelope structure recall')
        self.assertEqual(len(self.calls), before + 2, 'Live fixture must record health and recall')
        self.assertEqual(self.calls[-1][:3], ('POST', '/v1/memories/recall', {'query': 'Runtime envelope structure recall', 'top_k': 5}))
        self.assertIn('matched 1 item(s)', output)
        self.assertIn('[0.90] spy', output)
        return output

    def test_normal_input_requires_live_fixture(self):
        self.assertNotIn('BODY MUST NOT BE INJECTED', self.positive_control())

    def test_credentials_have_zero_calls_and_no_disclosure(self):
        self.positive_control()
        for prompt in ('api_key = ' + SECRET, 'remember: password = synthetic-value', '记：token = synthetic-value'):
            before = list(self.calls)
            output = self.call(prompt)
            self.assertIn('contains a credential', output)
            self.assertEqual(self.calls, before)
            self.assertNotIn(SECRET, output + self.log.read_text(encoding='utf-8'))
        skipped = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()
                   if json.loads(line)['out'] == 'secret_skip']
        self.assertTrue(all('d' not in entry for entry in skipped))

    def test_bad_fixture_cannot_pass_positive_control(self):
        for response in ((200, b'not json'), (401, {}), (500, {})):
            self.responses['POST', '/v1/memories/recall'] = response
            with self.assertRaises(AssertionError):
                self.positive_control()

    def test_launcher_rejects_processes_external_connections_and_agent_files(self):
        for action in ("import subprocess; subprocess.run([sys.executable, '-c', 'pass'])",
                       "import socket; socket.create_connection(('127.0.0.1', 1))",
                       "open('agent.json')"):
            self.launcher.write_text(LAUNCHER.replace("runpy.run_path(sys.argv[0], run_name='__main__')", action), encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'forbidden external action'):
                self.call('ordinary input')
            self.denied.unlink()
        self.assertEqual(self.calls, [])

    def test_session_uses_runtime_health(self):
        output = self.call(event='SessionStart')
        self.assertIn('respire memory discipline', output)
        self.assertEqual([path for _, path, _, _ in self.calls], ['/v1/health'])

    def test_session_rules_include_shared_store_policy(self):
        for guidance in (self.call(event='SessionStart'), hook.STORE_PENDING, hook.STORE_NUDGE):
            self.assertEqual(guidance.count(hook.STORE_OPERATIONS), 1)
        self.assertIn('any merge ONLY AFTER reading', hook.STORE_OPERATIONS)

    def test_session_auth_error_is_explicit(self):
        self.responses['GET', '/v1/health'] = (401, {})
        output = self.call(event='SessionStart')
        self.assertIn('Runtime unavailable', output)
        self.assertNotIn('npm ', output)

    def test_unavailable_runtime_does_not_break_recall_or_stop(self):
        self.close_server()
        self.env['RSRS_RPC_PORT'] = str(self.server.server_port)
        self.assertEqual(self.call('ordinary input'), '')
        entries = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()]
        self.assertTrue(any(entry['out'] == 'error' for entry in entries))
        self.assertEqual(json.loads(self.call(event='Stop'))['decision'], 'block')
        self.assertEqual(self.call(event='Stop'), '')
        self.assertEqual(self.calls, [])

    def test_store_prefix_handoff_has_zero_http_calls(self):
        for prefix in ('store:', 'remember:', '记：', '存：', '记录：', '记住：'):
            output = self.call(prefix + ' durable fixture fact')
            for text in ('Nothing was written', '/v1/prompt', '/v1/agent-config', '/v1/memories/candidates',
                         'update > merge > attach > new', 'DO NOT retry automatically', 'ONLY AFTER reading',
                         'DO NOT execute engineering tasks', '/v1/memories/receipts/'):
                self.assertIn(text, output)
        self.assertEqual(self.calls, [])

    def test_stop_nudge_is_independent_of_store_prefix(self):
        output = json.loads(self.call(event='Stop'))
        self.assertEqual(output['decision'], 'block')
        reason = output['reason']
        for text in ('Memory check (automatic, once)', 'store new facts', '/v1/prompt', '/v1/agent-config',
                     'update > merge > attach > new', 'DO NOT retry automatically',
                     'With no new facts, end without repeating the answer.'):
            self.assertIn(text, reason)
        for text in ('store pending', 'Nothing was written', 'This prefix', 'memory storage ONLY',
                     'DO NOT execute engineering tasks'):
            self.assertNotIn(text, reason)
        self.assertEqual(self.calls, [])

    def test_skips_and_skill_prefix(self):
        for prompt in ('', 'k', '/nomem recall this', '#nomem recall this'):
            self.assertEqual(self.call(prompt), '')
        self.assertEqual(self.calls, [])
        self.assertIn('auto-recall', self.call('$skill: respire useful project fact'))
        self.assertEqual(self.calls[-1][2]['query'], 'useful project fact')

    def test_disabled_and_unknown_events_have_zero_calls(self):
        self.assertEqual(self.call('ordinary input', config={'enabled': False}), '')
        self.assertEqual(self.call(event='SessionStart', config={'session_rules': False}), '')
        self.assertEqual(self.call(event='Unknown'), '')
        self.assertEqual(self.calls, [])

    def test_recall_shape_and_threshold(self):
        for body in ({}, {'hits': {}}, {'hits': [{'memory': [], 'score': 1}]}, {'hits': []}):
            self.responses['POST', '/v1/memories/recall'] = (200, body)
            self.assertEqual(self.call('ordinary input'), '')
        self.responses.clear()
        self.assertEqual(self.call('ordinary input', config={'recall_threshold': 0.95}), '')

    def test_stop_once_per_request_and_session(self):
        self.call('ordinary input')
        before = list(self.calls)
        self.assertEqual(json.loads(self.call(event='Stop'))['decision'], 'block')
        self.assertEqual(self.call(event='Stop'), '')
        self.assertEqual(self.call(event='Stop', active=True), '')
        self.assertEqual(json.loads(self.call(event='Stop', session='s2'))['decision'], 'block')
        self.assertEqual(self.calls, before)
        self.call('/nomem new request')
        self.assertEqual(json.loads(self.call(event='Stop'))['decision'], 'block')
        self.assertEqual(self.calls, before)
        blocker = self.case / 'not-a-directory'
        blocker.write_text('blocked', encoding='utf-8')
        self.env['RESPITE_TURN_STATE'] = str(blocker / 'state')
        self.assertEqual(self.call(event='Stop'), '')
        self.assertEqual(self.calls, before)

    def test_stop_throttle_and_disable(self):
        for index in range(3):
            self.call('/nomem new request')
            output = self.call(event='Stop', config={'store_nudge_every': 3})
            self.assertEqual(bool(output), index == 2)
        self.call('/nomem fresh request')
        self.assertEqual(self.call(event='Stop', config={'store_nudge_every': 0}), '')
        self.assertTrue(self.call(event='Stop'))
        self.assertEqual(self.calls, [])

    def test_disabled_config_does_not_disable_write_guard(self):
        output = self.call(event='PreToolUse', config={'enabled': False}, tool='memory_extract', tool_input={})
        self.assert_denied(json.loads(output))
        self.assertEqual(self.calls, [])


class WriteGuard(RuntimeFixture):
    def test_all_six_tools_and_namespaced_forms_are_denied(self):
        for action in ('remember', 'update', 'attach', 'extract', 'forget', 'restore', 'merge'):
            for prefix in ('memory_', 'mcp__respire__memory_', 'functions.memory_'):
                self.assert_denied(hook.on_pre_tool_use({'tool_name': prefix + action, 'tool_input': {'parent_id': PARENT}}))
        self.assertEqual(self.calls, [])

    def test_valid_create_dequotes_and_verifies_parent_with_bearer(self):
        command = self.command().replace('curl ', "'cu'rl ").replace('/v1/memories\'', "/v1/'memories'\'")
        self.assertEqual(self.guard(command), '')
        self.assert_read_only_guard()
        self.assertIn('/v1/memories/' + PARENT, [path for _, path, _, _ in self.calls])

    def test_curl_short_and_long_options(self):
        for flags in ('-sS', '-qsS', '--silent --show-error'):
            self.assertEqual(self.guard(self.command(flags=flags)), '')
        command = self.command().replace('-sS -XPOST', '-sSXPOST')
        self.assertEqual(self.guard(command), '')
        command = self.command().replace('-XPOST', '--request=POST').replace('-H\'', '--header=\'').replace('-d\'', '--json=\'')
        self.assertEqual(self.guard(command), '')
        self.assert_read_only_guard()

    def test_short_parent_resolves_before_get(self):
        payload = {'content': 'fact', 'parent_id': PARENT[:8], 'expected_scope': SCOPE}
        self.assertEqual(self.guard(self.command(payload)), '')
        paths = [path for _, path, _, _ in self.calls]
        self.assertIn('/v1/memories/resolve?prefix=' + PARENT[:8], paths)
        self.assertIn('/v1/memories/' + PARENT, paths)
        self.assert_read_only_guard()

    def test_missing_parent_force_clear_and_bad_ids_are_denied(self):
        for patch_value in ({'parent_id': None}, {'parent_id': ''}, {'parent_id': 'missing'},
                            {'force': True}, {'clear_parent': True}, {'merge_ids': [TARGET]}):
            payload = dict(content='fact', importance='important', parent_id=PARENT, expected_scope=SCOPE)
            payload.update(patch_value)
            self.assert_denied(self.guard(self.command(payload)))
        for importance in ('important', None):
            self.assert_denied(self.guard(self.command({'content': 'fact', 'importance': importance, 'expected_scope': SCOPE})))

    def test_merge_requires_parent_even_when_trivial(self):
        payload = {'content': 'combined', 'ids': [TARGET], 'importance': 'trivial', 'expected_scope': SCOPE}
        self.assert_denied(self.guard(self.command(payload, path='/v1/memories/merge')))
        payload['parent_id'] = PARENT
        self.assertEqual(self.guard(self.command(payload, path='/v1/memories/merge')), '')
        self.assert_read_only_guard()

    def test_attach_update_delete_and_promotion(self):
        for payload, method in (({'parent_id': PARENT}, 'PATCH'), ({'importance': 'important'}, 'PATCH'), ({}, 'DELETE')):
            self.assertEqual(self.guard(self.command(dict(payload, expected_scope=SCOPE), method, '/v1/memories/' + TARGET)), '')
        self.assert_read_only_guard()
        self.entries[TARGET]['parent_id'] = None
        self.assert_denied(self.guard(self.command({'importance': 'important', 'parent_id': PARENT, 'expected_scope': SCOPE}, 'PATCH', '/v1/memories/' + TARGET)))

    def test_self_parent_and_importance_downgrade_are_denied(self):
        self.assert_denied(self.guard(self.command({'parent_id': TARGET[:8], 'expected_scope': SCOPE}, 'PATCH', '/v1/memories/' + TARGET)))
        self.assert_denied(self.guard(self.command({'importance': 'trivial', 'expected_scope': SCOPE}, 'PATCH', '/v1/memories/' + PARENT)))

    def test_auth_scope_and_workspace_errors_deny(self):
        self.assert_denied(self.guard(self.command(token='invalid-bearer')))
        for scope in ({}, dict(SCOPE, account_id='other'), dict(SCOPE, generation=2), dict(SCOPE, generation=True)):
            self.assert_denied(self.guard(self.command({'content': 'fact', 'parent_id': PARENT, 'expected_scope': scope})))
        for key, value in (('workspace_mode', 'readonly'), ('workspace_mode', 'off'), ('store_ready', False),
                           ('status', 'starting'), ('account_id', None)):
            with patch.dict(self.health, {key: value}):
                self.assert_denied(self.guard(self.command()))

    def test_trivial_root_still_requires_authenticated_access(self):
        payload = {'content': 'process note', 'importance': 'trivial', 'expected_scope': SCOPE}
        self.assert_denied(self.guard(self.command(payload, token='invalid-bearer')))
        self.assertEqual(self.guard(self.command(payload)), '')
        self.responses['GET', '/v1/memories'] = (200, {})
        self.assert_denied(self.guard(self.command(payload)))

    def test_selected_space_is_verified(self):
        payload = {'content': 'fact', 'parent_id': PARENT, 'expected_scope': dict(SCOPE, space_id='fixture-space'), 'space_id': 'fixture-space'}
        self.assertEqual(self.guard(self.command(payload)), '')
        self.assertIn('/v1/memories/' + PARENT + '?space_id=fixture-space', [path for _, path, _, _ in self.calls])
        payload['space_id'] = 'other'
        self.assert_denied(self.guard(self.command(payload)))
        payload['space_id'] = 'fixture-space'
        self.entries[PARENT]['space_id'] = 'other'
        self.assert_denied(self.guard(self.command(payload)))

    def test_parent_errors_malformed_resolve_and_content_deny(self):
        for response in ((404, {}), (401, {}), (200, {}), (200, {'id': PARENT, 'content': 42}),
                         (200, {'id': TARGET, 'content': 'wrong record'}), (200, b'bad json')):
            self.responses['GET', '/v1/memories/' + PARENT] = response
            self.assert_denied(self.guard(self.command()))
        self.responses.clear()
        self.responses['GET', '/v1/memories/resolve'] = (409, {})
        self.assert_denied(self.guard(self.command()))

    def test_command_cmd_and_script_are_all_checked(self):
        for name in ('Shell', 'exec', 'Bash', 'functions.exec_command', 'powershell'):
            for key in ('command', 'cmd', 'script'):
                payload = {'command': 'echo safe', key: self.command({'content': 'missing parent', 'expected_scope': SCOPE})}
                self.assert_denied(hook.on_pre_tool_use({'tool_name': name, 'tool_input': payload}))
        for value in ([], {}, 42, None):
            self.assert_denied(hook.on_pre_tool_use({'tool_name': 'Shell', 'tool_input': {'cmd': value}}))

    def test_opaque_and_ambiguous_curl_mutations_are_denied(self):
        for command in ('bash -c ' + repr(self.command()), 'env X=1 ' + self.command(),
                        'echo "$(' + self.command() + ')"', self.command().replace('-sS', '-L'),
                        self.command().replace('-sS', '--config options'), self.command().replace('-sS', '--next'),
                        self.command().replace("-d'", "-d'@"), self.command().replace('-sS', '-sS $EXTRA'),
                        self.command().replace('/v1/memories', '/v1/./memories'),
                        self.command().replace('/v1/memories', '/v1/%6demories'),
                        self.command().replace('/v1/memories', '/v1/{mem,other}ories'),
                        self.command().replace('/v1/memories', '/v1/memor[i-j]es'),
                        self.command() + ' ' + self.url + '/v1/memories',
                        self.command().replace('-sS', '-XGET'), self.command() + " -H'X-HTTP-Method-Override: DELETE'",
                        "curl -XPOST '" + self.url + "/v1/memories' -d '{}'", 'rsrs remember fact --force'):
            with self.subTest(command=command):
                self.assert_denied(self.guard(command))

    def test_read_only_inspection_is_not_a_memory_write(self):
        for command in ("rg '/v1/memories' README.md", "grep '/v1/memories' README.md",
                        "git grep '/v1/memories'", "find . -path '*/v1/memories*'",
                        "rg.exe -n '/v1/memories' README.md",
                        "C:/tools/rg.exe '/v1/memories' README.md",
                        "git --no-pager grep '/v1/memories'",
                        "C:/tools/git.exe --no-pager grep -n '/v1/memories'",
                        "rg 'rsrs remember /v1/memories' README.md",
                        "jq '.paths[\"/v1/memories\"]' openapi.json",
                        "sed -n 's|/v1/memories|route|p' openapi.json",
                        "sed -n -e 's|/v1/memories|route|p' openapi.json",
                        "sed -n '/e /p' docs/v1/memories.md",
                        "sed -n '/e /s|old|new|gIp' docs/v1/memories.md",
                        r"sed -n '/e\//p' docs/v1/memories.md",
                        "awk '/[/]v1[/]memories/ {print}' openapi.json",
                        "awk '/e|f/ {print \"a|b\"}' docs/v1/memories.md",
                        "awk 'NF == 1 || NF == 2 {print}' docs/v1/memories.md",
                        *(tool + " '/v1/memories'" for tool in ('cat', 'head', 'tail', 'less', 'ls'))):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), '')
        self.assertEqual(self.calls, [])

    def test_runtime_route_mentions_without_writers_are_allowed(self):
        for command in ('git log -S /v1/memories', 'git show HEAD -- /v1/memories',
                        'git diff -- /v1/memories', 'npm test -- /v1/memories',
                        'echo /v1/memories', 'printf /v1/memories'):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), '')
        self.assertEqual(self.calls, [])

    def test_runtime_route_network_and_executor_sinks_are_denied(self):
        for sink in ('nc', 'ncat', 'netcat', 'socat'):
            for command in (sink + ' http://127.0.0.1:15169/v1/memories',
                            'printf "POST /v1/memories HTTP/1.1" | ' + sink + ' 127.0.0.1 15169',
                            'echo /v1/memories | cat | ' + sink + ' 127.0.0.1 15169',
                            'printf /v1/health | C:/tools/' + sink + '.exe 127.0.0.1 15169'):
                with self.subTest(command=command):
                    self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_runtime_scripts_are_detected_across_pipeline_and_wrappers(self):
        script = 'import urllib.request; urllib.request.urlopen("/v1/memories", data=b"{}")'
        for executor in ('python', 'python3', 'python3.12', 'node', 'sh', 'bash -s',
                         'C:/tools/python3.exe'):
            for wrapper in ('', 'env ', 'env MODE=test command ', 'sudo -u root ',
                            'timeout -s TERM 5 ', 'env MODE=test sudo timeout 5 '):
                command = 'printf ' + shlex.quote(script) + ' | ' + wrapper + executor
                with self.subTest(command=command):
                    with self.assertRaisesRegex(ValueError, 'opaque Runtime executor'):
                        hook._memory_writes(command)
        for command in ('env python3 -c ' + shlex.quote(script),
                        'printf /v1/health | bash -s', 'printf /memories | node',
                        'printf 15169 | python3', 'bash -s | cat /v1/memories',
                        'python3 -c \'print("/v1/health", {})\''):
            with self.subTest(command=command):
                self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_read_only_curl_options_are_allowed_but_writes_stay_strict(self):
        for flags in ('-sL', '--compressed', '-IL', '-LXGET', '--compressed -XHEAD',
                      '-L --request=OPTIONS'):
            with self.subTest(flags=flags):
                self.assertEqual(self.guard('curl ' + flags + ' ' + self.url + '/v1/memories'), '')
        for flags in ('-sLFpayload', '-sLTfile', '--data-urlencode=x=y',
                      '--data-ascii={}', '--form=x=y', '--upload-file=file'):
            with self.subTest(flags=flags):
                self.assert_denied(self.guard('curl ' + flags + ' ' + self.url + '/v1/memories'))
        for flags in ('-L', '--compressed'):
            for method in ('GET', 'HEAD', 'OPTIONS', 'POST', 'DELETE'):
                with self.subTest(flags=flags, method=method):
                    self.assert_denied(self.guard(self.command(method=method, flags=flags)))
        self.assertEqual(self.calls, [])

    def test_xargs_inspection_is_allowed_but_write_clients_are_denied(self):
        for command in ('rg /v1/memories | xargs wc -l',
                        'rg /v1/memories | env xargs -r -n 1 wc -l',
                        'rg /v1/memories | xargs -I{} wc -l {}',
                        'printf /v1/memories | xargs echo',
                        'echo /v1/memories | xargs',
                        'curl -d data https://example.invalid/upload; rg /v1/memories'):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), '')
        for client in ('curl -XPOST', 'wget --method=POST', 'http POST', 'https POST',
                       'fetch', 'Invoke-RestMethod -Method Post', 'Invoke-WebRequest',
                       'nc 127.0.0.1 15169', 'python3'):
            for wrapper in ('', 'env ', 'sudo -u root ', 'timeout 5 '):
                command = 'rg /v1/memories | xargs -r -n 1 ' + wrapper + client
                with self.subTest(command=command):
                    self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_executing_sed_and_awk_are_denied(self):
        for command in ("sed '1e curl -XDELETE http://localhost:15169/v1/memories/abc' input.txt",
                        "sed 's|.*|curl -XDELETE http://localhost:15169/v1/memories/abc|e' input.txt",
                        "sed -e 's|.*|curl -XDELETE http://localhost:15169/v1/memories/abc|ge' input.txt",
                        "sed 's|.*|curl -XDELETE http://localhost:15169/v1/memories/abc|gIe' input.txt",
                        "sed -e's|.*|curl -XDELETE http://localhost:15169/v1/memories/abc|gIe' input.txt",
                        "sed --expression='s|.*|curl -XDELETE http://localhost:15169/v1/memories/abc|gIe' input.txt",
                        "sed '/e /e curl -XDELETE http://localhost:15169/v1/memories/abc' input.txt",
                        r"sed 's|a\|b|curl -XDELETE http://localhost:15169/v1/memories/abc|gIe' input.txt",
                        'awk \'BEGIN {system("curl -XDELETE http://localhost:15169/v1/memories/abc")}\'',
                        'awk \'BEGIN {system ("curl -XDELETE http://localhost:15169/v1/memories/abc")}\'',
                        'awk \'BEGIN {print "" | "curl -XDELETE http://localhost:15169/v1/memories/abc"}\'',
                        'awk \'BEGIN {x = 2 / 1; print "" | "curl -XDELETE http://localhost:15169/v1/memories/abc"}\'',
                        'awk \'BEGIN {print "" |& "curl -XDELETE http://localhost:15169/v1/memories/abc"}\''):
            with self.subTest(command=command):
                self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_opaque_http_and_script_requests_are_still_denied(self):
        for tool in ('wget', 'http', 'https', 'fetch', 'python', 'node', 'powershell', 'bash',
                     'Invoke-RestMethod', 'Invoke-WebRequest'):
            with self.subTest(tool=tool):
                self.assert_denied(self.guard(tool + " '" + self.url + "/v1/memories'"))
        for command in ('rg "$(' + self.command() + ')" README.md',
                        'rg --pre ' + shlex.quote(self.command()) + ' README.md',
                        'find . -exec ' + self.command() + ' {} +',
                        'git grep --open-files-in-pager=' + shlex.quote(self.command()) + ' match',
                        "rg '/v1/memories' README.md; " + self.command({'content': 'missing parent'})):
            with self.subTest(command=command):
                self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_dynamic_requests_are_denied_without_literal_memory_route(self):
        split_url = 'A=http://127.0.0.1:; B=151; C=69; D=/v; E=1; F=/mem; G=ories; '
        for command in (split_url + 'curl -XPOST "$A$B$C$D$E$F$G" -d "{}"',
                        split_url + 'curl -fsSXDELETE "$A$B$C$D$E$F$G"',
                        split_url + 'wget --method=POST "$A$B$C$D$E$F$G"',
                        split_url + 'wget --body-data="{}" "$A$B$C$D$E$F$G"',
                        'curl -XPOST "$URL" -d "{}"',
                        'wget --method=POST %BASE%%PATH%',
                        'A=http://127.0.0.1:15169; B=/v1; C=/memories; curl -XPOST "$A$B$C" -d "{}"',
                        'A=http://127.0.0.1:15169; B=/v1; C=/memories; wget --method=POST "$A$B$C"',
                        'curl -XPOST "$RSRS_URL" -d "{}"',
                        'curl.exe -XPOST "$RSRS_BASE/$m" -d "{}"',
                        'C:/tools/curl.exe -XPOST %RSRS_BASE%%m% -d "{}"',
                        'wget --method=POST "$RSRS_URL"',
                        'wget.exe --method=POST %RSRS_BASE%%m%',
                        'bash -lc \'curl -XPOST "$RSRS_BASE/$m" -d "{}"\'',
                        'sh -c \'wget --method=POST "$RSRS_URL"\'',
                        'cmd.exe /c "curl -XPOST %RSRS_BASE%%m% -d {}"',
                        'powershell.exe -Command \'Invoke-RestMethod -Method Post $RSRS_URL\'',
                        'curl -XPOST "http://127.0.0.1:15169/$m" -d "{}"',
                        'python -c \'import urllib.request; u="http://127.0.0.1:15169"; '
                        'urllib.request.urlopen(u + "/v1/" + "memories", data=b"{}")\'',
                        'node --eval \'fetch("http://localhost" + "/v1/" + "memories", {method: "POST"})\'',
                        'node --eval \'fetch(process.env.RSRS_URL, {method: "POST"})\'',
                        'echo "$(curl -XPOST "$RSRS_URL" -d "{}")"',
                        'rg "$(curl -XPOST "$RSRS_URL" -d "{}")" README.md',
                        'rg.exe --pre helper.py RSRS_RPC_PORT README.md'):
            with self.subTest(command=command):
                self.assertNotIn('/v1/memories', command)
                self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_literal_nonmemory_commands_are_allowed(self):
        for command in ('curl https://example.invalid/health',
                        'wget https://example.invalid/file.txt',
                        'python -B scripts/validate_plugin.py'):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), '')
        self.assertEqual(self.calls, [])

    def test_ordinary_shell_commands_are_allowed(self):
        for command in ('echo $HOME', 'date +%Y%m%d', "python3 -c 'print(1)'",
                        "git commit -m 'docs: /v1/memories'"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), '')
        self.assertEqual(self.calls, [])

    def test_unrelated_windows_paths_skip_tokenization(self):
        with patch.object(hook, '_shell_words', wraps=hook._shell_words) as tokenize:
            for command in ('Get-ChildItem C:\\', 'cd "C:\\"'):
                with self.subTest(command=command):
                    self.assertEqual(self.guard(command), '')
            tokenize.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_tokenizer_errors_require_raw_write_intent_to_deny(self):
        for command in ('Get-ChildItem C:\\memories\\', 'cd "C:\\memories\\"',
                        'Get-ChildItem "C:\\memories\\" -Filter update',
                        'Get-ChildItem "C:\\memories\\" -Filter remember',
                        'Get-ChildItem "C:\\memories\\" -Filter Post',
                        'Get-ChildItem "C:\\memories\\" -Filter DELETE',
                        'Get-ChildItem "C:\\memories\\" -Filter --data',
                        'curl -XGET "http://localhost:15169/v1/memories',
                        'curl -X GET "http://localhost:15169/v1/memories',
                        'curl -fsS "http://localhost:15169/v1/memories',
                        "jq '.paths[\"/v1/memories\"] openapi.json"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), '')
        for command in ('cd "C:\\memories\\"; $M=\'DE\'+\'LETE\'; '
                        'curl --request $M --url "http://127.0.0.1:15169/v1/memories/abc"',
                        'cd "C:\\memories\\"; $M=\'PO\'+\'ST\'; '
                        'wget --method=$M "http://127.0.0.1:15169/v1/memories"',
                        '$M=\'DE\'+\'LETE\'; powershell -Command "Invoke-RestMethod -Method $M '
                        'http://localhost/v1/memories"',
                        'cd "C:\\memories\\"; $M=\'DE\'+\'LETE\'; '
                        'powershell -Command "Invoke-RestMethod -Method $M http://localhost/v1/memories"',
                        'curl -XPOST "http://localhost:15169/v1/memories',
                        'curl --data "{}" "http://localhost:15169/v1/memories',
                        'python -c \'requests.post("/v1/memories")',
                        "rsrs remember 'fact"):
            with self.subTest(command=command):
                self.assert_denied(self.guard(command))
        self.assertEqual(self.calls, [])

    def test_sequences_redirections_and_literal_echo(self):
        for command in ('echo ok && ' + self.command(), '2>/dev/null ' + self.command(),
                        self.command() + ' >out.log', self.command().replace('curl ', 'curl 2>&1 ')):
            self.assertEqual(self.guard(command), '')
        for prefix in (self.command(), "git commit -m 'docs: /v1/memories'", 'echo $HOME'):
            with self.subTest(prefix=prefix):
                self.assert_denied(self.guard(prefix + '; ' + self.command({'content': 'missing parent', 'expected_scope': SCOPE})))
        before = list(self.calls)
        for command in ('echo ' + shlex.quote(self.command()), 'printf ok', 'curl ' + self.url + '/v1/memories',
                        self.command({}, path='/v1/memories/recall'), self.command({}, path='/v1/memories/candidates')):
            self.assertEqual(self.guard(command), '')
        self.assertEqual(self.calls, before)

    def test_secret_payloads_are_never_sent(self):
        for payload in ({'content': SECRET}, {'content': 'fact', 'tags': [{'api_key': 'fixture-value'}]}):
            self.assert_denied(self.guard(self.command(dict(payload, parent_id=PARENT, expected_scope=SCOPE))))
        self.assertEqual(self.calls, [])

    def test_guard_budget_and_transport_failure_deny(self):
        with patch.object(hook.time, 'monotonic', side_effect=[0, 17]):
            self.assert_denied(self.guard(self.command()))
        with patch.object(hook, 'RuntimeClient', side_effect=RuntimeError('timeout', 'fixture timeout')):
            self.assert_denied(self.guard(self.command()))
        self.assertEqual(self.calls, [])

    def test_host_deny_is_static_json_and_exit_zero(self):
        output = self.call(event='PreToolUse', tool_input={'command': self.command({'content': 'synthetic-private-body', 'expected_scope': SCOPE})})
        self.assert_denied(json.loads(output))
        self.assertNotIn('synthetic-private-body', output)
        self.assertEqual(self.calls, [])

    def test_runtime_client_large_unicode_write_and_readback(self):
        runtime = RuntimeClient(url=self.url, token='fixture-bearer', expected_scope=SCOPE)
        payload = {'content': '事实与证据。' * 20000, 'title': 'fixture fact', 'project': 'fixture-project',
                   'tags': ['fixture-tag'], 'parent_id': PARENT, 'operation_id': 'fixture-write'}
        result = runtime.write(payload)
        actual = runtime.request('GET', '/v1/memories/' + result['id'])
        for key, value in payload.items():
            self.assertEqual(actual[key], value)
        submitted = next(body for method, path, body, _ in self.calls if method == 'POST' and path == '/v1/memories')
        self.assertEqual(submitted['expected_scope'], SCOPE)
        self.assertNotIn('expected_scope', payload)


def assert_versions(root):
    market=json.loads((root/'.claude-plugin/marketplace.json').read_text(encoding='utf-8'))
    entries=[entry for entry in market['plugins'] if entry['name']=='respire']
    manifest=json.loads((root/'.codex-plugin/plugin.json').read_text(encoding='utf-8'))
    hook=re.search(r'^VERSION = "([^"]+)"',(root/'hooks/respire.py').read_text(encoding='utf-8'),re.M).group(1)
    if len(entries)!=1 or hook!=manifest['version'] or ('version' in entries[0] and entries[0]['version']!=manifest['version']):
        raise ValueError('Plugin/hook/marketplace version mismatch')

class VersionConsistency(unittest.TestCase):
    def test_versions_match(self):
        assert_versions(ROOT)

    def test_manifest_describes_runtime_store_requests(self):
        manifest = json.loads((ROOT / '.codex-plugin/plugin.json').read_text(encoding='utf-8'))
        descriptions = manifest['description'] + ' ' + manifest['interface']['longDescription']
        self.assertIn('Runtime', descriptions)
        self.assertIn('/v1', descriptions)
        self.assertIn('requests storage', descriptions)
        self.assertIn('writes nothing', descriptions)
        self.assertNotIn('stores instantly', descriptions)
        self.assertNotIn('rsrs register', descriptions)
        self.assertNotIn('(CLI:', descriptions)

    def test_each_mismatch_is_rejected(self):
        for component in ('marketplace','manifest','hook'):
            with self.subTest(component=component), tempfile.TemporaryDirectory(prefix='version-negative-') as directory:
                fixture=Path(directory)
                for name in ('.claude-plugin', '.codex-plugin', 'hooks'):
                    shutil.copytree(ROOT/name,fixture/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
                if component=='hook':
                    path=fixture/'hooks/respire.py'
                    path.write_text(re.sub(r'^VERSION = "[^"]+"','VERSION = "999.0.0"',path.read_text(encoding='utf-8'),count=1,flags=re.M),encoding='utf-8')
                else:
                    path=fixture/('.claude-plugin/marketplace.json' if component=='marketplace' else '.codex-plugin/plugin.json')
                    doc=json.loads(path.read_text(encoding='utf-8'))
                    if component=='marketplace':
                        next(entry for entry in doc['plugins'] if entry['name']=='respire')['version']='999.0.0'
                    else:doc['version']='999.0.0'
                    path.write_text(json.dumps(doc),encoding='utf-8')
                with self.assertRaises(ValueError):assert_versions(fixture)

    def test_empty_delete_verifies_scope_without_body(self):
        import respire_runtime
        sent = []
        client = respire_runtime.RuntimeClient(url='http://127.0.0.1:15169', token='t')
        h = {'status': 'ready', 'store_ready': True, 'workspace_mode': 'normal', 'account_id': 'a1', 'instance_id': 'i1', 'generation': 1, 'capabilities': []}
        client.health_info = h
        client.health = lambda: h
        client._send = lambda url, path, method='GET', body=None, timeout=1000, owner_token=None, proof=None: (h if path == '/v1/health' else sent.append((method, path, body)) or None)
        client.request('DELETE', '/v1/memories/00000000-0000-0000-0000-000000000001')
        self.assertEqual(sent, [('DELETE', '/v1/memories/00000000-0000-0000-0000-000000000001', None)])

    def test_422_and_503_problem_details_and_m18_rules(self):
        import http.server, threading
        import respire_runtime
        from respire import RULES
        for phrase in ('candidate_review_required', 'exact_revision', 'index_pending', '【Cause】', '【Action】', '【Result】', 'query-log/mark'):
            self.assertIn(phrase, RULES)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                self.send_response(422)
                self.send_header('Content-Type', 'application/problem+json')
                self.end_headers()
                self.wfile.write(b'{"code":"candidate_review_required","detail":"review candidates"}')
            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            c = respire_runtime.RuntimeClient(url=f'http://127.0.0.1:{srv.server_address[1]}', token='t')
            with self.assertRaises(respire_runtime.RuntimeError) as ctx:
                c._send(c.target, '/v1/memories', 'POST', {'content': 'x'})
            self.assertEqual(ctx.exception.code, 'candidate_review_required')
            self.assertEqual(ctx.exception.status, 422)
            self.assertEqual(ctx.exception.problem['code'], 'candidate_review_required')
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
