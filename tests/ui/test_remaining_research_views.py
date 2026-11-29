from __future__ import annotations

from dataclasses import asdict, replace
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.harmony_logs import HarmonyLogEvent, HarmonyLogSnapshot
from gui.http_proxy import HttpFlow
from gui.input_recording import InputEvent
from gui.network_monitor import NetworkPacket, NetworkSnapshot, NetworkSocket, PacketSnapshot
from gui.provisioning import ProvisioningProfile
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.research_workspace import ResearchArtifact, ResearchSession, ResearchWorkspaceSnapshot
from gui.syscall_trace import SyscallEvent, TraceSnapshot
from gui.views import harmony_logs, http_proxy, network, provisioning, recording, research_dialog, syscalls, workspace
from tests.ui.view_test_support import ViewTestCase


class RemainingResearchViewTests(ViewTestCase):
    def load_data(self):
        socket = NetworkSocket('TCP', '10.0.2.15:1234', '192.0.2.1:443', 123, 0, 'browser', 'Established', 2, 3, 42)
        self.app.network_snapshot = NetworkSnapshot((socket,), 1, 0, 0, 1, '')
        self.app.network_sockets_filtered = (socket,)
        packet = NetworkPacket(1, '12:30:00', 'TLS', '10.0.2.15:1234', '192.0.2.1:443', 128, 'ClientHello', b'hello')
        self.app.network_packets = PacketSnapshot((packet,), 1, 0, '/unused/capture.pcap')
        self.app.network_packets_filtered = (packet,)
        flow = HttpFlow('flow', 1.0, 1.1, 'GET', 'https', 'example.test', 443, '/', 'https://example.test/',
                        'HTTP/2', 200, 'OK', (('Accept', '*/*'),), (('Content-Type', 'text/plain'),),
                        b'', b'hello', 0, 5, False, False, 'client', 'server', '')
        self.app.http_proxy = replace(self.app.http_proxy, running=True, guest_routed=True,
                                      flows=(flow,), total=1, certificate='/unused/ca.pem')
        self.app.http_proxy_filtered = (flow,)
        log = HarmonyLogEvent('12:30:00', 'Hilog', 'INFO', 123, 124, 'test', 'Browser', 'Page loaded')
        self.app.harmony_logs = HarmonyLogSnapshot('Running', (log,), 1, 0, ('Hilog',), '')
        self.app.harmony_logs_filtered = (log,)
        event = InputEvent(1, 'Touch', 'click', 10, 20, 10, 20, 1.0, 'Ready', {})
        self.app.input_recording = replace(self.app.input_recording, events=(event,))
        self.app.input_events_filtered = (event,)
        self.app.screen_recording = replace(self.app.screen_recording, path=self.root / 'screen.mp4')
        profile = ProvisioningProfile('profile', 'Test profile')
        self.app.provisioning_profiles = [profile]
        self.app.provisioning_selected = 0
        self.app.provisioning_form = asdict(profile)
        session = ResearchSession('session', 'Test session', 'Description', 'test', self.instance.id)
        artifact = ResearchArtifact('artifact', 'session', 'Report', 'File', 'local', 'report.txt', 5, 'abc')
        self.app.workspace_snapshot = ResearchWorkspaceSnapshot((session,), (artifact,))
        self.app.workspace_session_index = 0
        self.app.workspace_artifacts = (artifact,)
        self.backend.research_session_directory.return_value = self.root / 'session'
        self.backend.research_artifact_path.return_value = self.root / 'session' / 'report.txt'
        syscall = SyscallEvent(1.0, 'browser', 123, 124, 0, 0, 'read', (3, 4096, 5), result=5, duration_us=10)
        self.app.syscall_trace = TraceSnapshot('Running', (syscall,), 1, 0, '')

    def test_coordinator_delegates_preserve_arguments(self):
        for method, module, target, args in (
            ('_render_network_monitor_modal', network, 'render', (RESEARCH_TOOL_BY_KEY['network'], self.instance)),
            ('_render_network_packets', network, 'render_packets', (self.instance,)),
            ('_render_http_proxy_modal', http_proxy, 'render', (RESEARCH_TOOL_BY_KEY['http-proxy'], self.instance)),
            ('_render_http_proxy_details', http_proxy, 'render_details', ()),
            ('_render_harmony_logs_modal', harmony_logs, 'render', (RESEARCH_TOOL_BY_KEY['logs'], self.instance)),
            ('_harmony_log_level_text', harmony_logs, 'render_level', ('INFO',)),
            ('_render_input_recording_modal', recording, 'render', (RESEARCH_TOOL_BY_KEY['recording'], self.instance)),
            ('_render_provisioning_modal', provisioning, 'render', (RESEARCH_TOOL_BY_KEY['provisioning'], self.instance)),
            ('_render_research_workspace_modal', workspace, 'render', (RESEARCH_TOOL_BY_KEY['workspace'], self.instance)),
            ('_render_workspace_session_form', workspace, 'render_session_form', (self.instance,)),
            ('_render_workspace_note_form', workspace, 'render_note_form', ()),
            ('_render_syscall_trace_modal', syscalls, 'render', (RESEARCH_TOOL_BY_KEY['syscalls'], self.instance)),
            ('_render_research_modal', research_dialog, 'render', ()),
        ):
            with self.subTest(method=method), patch.object(module, target) as render:
                getattr(self.app, method)(*args)
                render.assert_called_once_with(self.app, *args)

    def test_loaded_tools_render_across_runtime_states_themes_and_sizes(self):
        self.load_data()
        for key in ('network', 'http-proxy', 'logs', 'recording', 'provisioning', 'workspace', 'syscalls'):
            for active, dark, size in ((True, False, (1400.0, 1000.0)), (False, True, (900.0, 720.0))):
                with self.subTest(key=key, active=active):
                    self.app.status_snapshot.running = active
                    self.app.dark = dark
                    self.render_tool(key, size=size)
        self.assertEqual(self.backend.start_application.call_count, 0)

    def test_busy_error_and_stream_transitions_render_with_loaded_data(self):
        self.load_data()
        for key, busy, error in (
            ('network', 'network_busy', 'network_error'), ('http-proxy', 'http_proxy_busy', 'http_proxy_error'),
            ('logs', None, 'harmony_log_error'), ('recording', 'input_operation_busy', 'input_error'),
            ('provisioning', 'provisioning_busy', 'provisioning_error'), ('workspace', 'workspace_busy', 'workspace_error'),
        ):
            with self.subTest(key=key):
                if busy:
                    setattr(self.app, busy, True)
                setattr(self.app, error, 'Test failure')
                self.render_tool(key)
                if busy:
                    setattr(self.app, busy, False)
                setattr(self.app, error, '')
        for state in ('Starting', 'Paused', 'Stopping', 'Failed'):
            with self.subTest(state=state):
                self.app.harmony_logs = replace(self.app.harmony_logs, state=state)
                self.app.input_recording = replace(self.app.input_recording, state=state)
                self.app.screen_recording = replace(self.app.screen_recording, state=state)
                self.app.syscall_trace = replace(self.app.syscall_trace, state=state)
                for key in ('logs', 'recording', 'syscalls'):
                    self.render_tool(key)

    def test_remaining_export_and_import_dialogs_keep_their_targets(self):
        self.load_data()
        for key, label, target, tab, module in (
            ('network', 'Export CSV', ('network-sockets', 'export'), None, network),
            ('network', 'Export CSV', ('network-packets', 'export'), 'Packets', network),
            ('logs', 'Export CSV', ('harmony-logs', 'export'), None, harmony_logs),
            ('recording', 'Export MP4', ('screen-recording', 'export'), None, recording),
            ('recording', 'Capture', ('screen-capture', 'save'), None, recording),
            ('recording', 'Export JSON', ('input-recording', 'export'), None, recording),
            ('syscalls', 'Export CSV', ('syscalls', 'export'), None, syscalls),
            ('workspace', 'Export Index', ('workspace-manifest', 'export'), None, workspace),
        ):
            with self.subTest(key=key, label=label, tab=tab), self.click(label), patch.object(module.pfd, 'save_file') as save:
                self.render_tool(key, tab=tab)
            self.assertTrue(save.called)
            self.assertEqual(self.app.file_dialog_target, target)
        with self.click('Import'), patch.object(workspace.pfd, 'open_file') as browse:
            self.render_tool('workspace')
        browse.assert_called_with('Import research artifact')
        self.assertEqual(self.app.file_dialog_target, ('workspace-import', 'artifact'))

    def test_network_socket_selection_filter_and_refresh(self):
        self.load_data()
        selectable = imgui.selectable

        def select(*args, **kwargs):
            selectable(*args, **kwargs)
            return True, True

        with patch.object(imgui, 'selectable', side_effect=select):
            self.render_tool('network')
        self.assertIs(self.app.network_selected, self.app.network_snapshot.sockets[0])
        self.app._load_network_sockets = Mock()
        with self.click('Refresh'):
            self.render_tool('network')
        self.app._load_network_sockets.assert_called_with()
        self.app.research_filter = 'missing'
        with patch.object(imgui, 'combo', return_value=(True, 0)):
            self.render_tool('network')
        self.assertEqual(self.app.network_sockets_filtered, ())
        self.assertIsNone(self.app.network_selected)

    def test_packet_payload_and_capture_callbacks(self):
        self.load_data()
        self.app.network_packet_selected = self.app.network_packets.packets[0]
        multiline = imgui.input_text_multiline
        with patch.object(imgui, 'input_text_multiline', wraps=multiline) as payload:
            self.render_tool('network', tab='Packets')
        self.assertEqual(payload.call_args.args[0], '##packet-payload')
        self.assertIn('hello', payload.call_args.args[1])
        self.app._start_network_capture = Mock()
        self.app._stop_network_capture = Mock()
        with self.click('Capture'):
            self.render_tool('network', tab='Packets')
        self.app._start_network_capture.assert_called_with()
        self.app.network_capturing = True
        with self.click('Stop'):
            self.render_tool('network', tab='Packets')
        self.app._stop_network_capture.assert_called_with()

    def test_pcap_export_is_blocked_until_capture_stops(self):
        self.load_data()
        for capturing in (True, False):
            self.app.network_capturing = capturing
            with self.subTest(capturing=capturing), self.click('Save PCAP'), patch.object(network.pfd, 'save_file') as save:
                self.render_tool('network', tab='Packets')
            if capturing:
                save.assert_not_called()
            else:
                self.assertEqual(self.app.file_dialog_target, ('network-pcap', 'save'))

    def test_http_request_and_response_tabs_remain_read_only(self):
        self.load_data()
        self.app.http_proxy_selected = self.app.http_proxy.flows[0]
        multiline = imgui.input_text_multiline
        for tab, identifier in (('Request', '##http-request'), ('Response', '##http-response')):
            with self.subTest(tab=tab), patch.object(imgui, 'input_text_multiline', wraps=multiline) as message:
                self.render_tool('http-proxy', tab=tab)
            self.assertEqual(message.call_args.args[0], identifier)
            self.assertEqual(message.call_args.args[3], imgui.InputTextFlags_.read_only)

    def test_http_proxy_lifecycle_ca_and_export_callbacks(self):
        self.load_data()
        self.app._operate_http_proxy = Mock()
        self.app._install_http_proxy_ca = Mock()
        for label, action in (('Stop', 'stop'), ('clear-http-proxy', 'clear')):
            with self.click(label):
                self.render_tool('http-proxy')
            self.app._operate_http_proxy.assert_called_with(action)
        with self.click('Install CA'):
            self.render_tool('http-proxy')
        self.app._install_http_proxy_ca.assert_called_with()
        for label, target in (('Export CSV', ('http-proxy-csv', 'export')),
                               ('Export HAR', ('http-proxy-har', 'export')), ('Save CA', ('http-proxy-ca', 'save'))):
            with self.subTest(label=label), self.click(label), patch.object(http_proxy.pfd, 'save_file'):
                self.render_tool('http-proxy')
            self.assertEqual(self.app.file_dialog_target, target)
        self.app.http_proxy = replace(self.app.http_proxy, running=False)
        with self.click('Start'):
            self.render_tool('http-proxy')
        self.app._operate_http_proxy.assert_called_with('start')

    def test_live_logs_start_pause_resume_stop_and_clear(self):
        self.load_data()
        self.app._start_harmony_logs = Mock()
        self.app._stop_harmony_logs = Mock()
        for state, label in (('Stopped', 'Start'), ('Running', 'Pause'), ('Paused', 'Resume'), ('Running', 'Stop')):
            self.app.harmony_logs = replace(self.app.harmony_logs, state=state)
            with self.subTest(state=state), self.click(label):
                self.render_tool('logs')
        self.app._start_harmony_logs.assert_called_with('Hilog')
        self.app._stop_harmony_logs.assert_called_with()
        self.backend.pause_harmony_logs.assert_called_with()
        self.backend.resume_harmony_logs.assert_called_with()
        with self.click('Clear'):
            self.render_tool('logs')
        self.backend.clear_harmony_logs.assert_called_with()
        self.assertTrue(self.app.harmony_logs_dirty)

    def test_recording_actions_replay_selection_and_close_cleanup(self):
        self.load_data()
        self.app._start_input_recording = Mock()
        self.app._stop_input_recording = Mock()
        self.app._start_screen_recording = Mock()
        self.app._stop_screen_recording = Mock()
        self.app._replay_input_events = Mock()
        for label, method in (('Start Input', '_start_input_recording'), ('Start Video', '_start_screen_recording')):
            with self.click(label):
                self.render_tool('recording')
            getattr(self.app, method).assert_called_with()
        self.app.input_event_selected = self.app.input_events_filtered[0]
        for label in ('Replay Filtered', 'Replay Selected'):
            with self.click(label):
                self.render_tool('recording')
            self.app._replay_input_events.assert_called_with(list(self.app.input_events_filtered))
        self.app.input_recording = replace(self.app.input_recording, state='Running')
        self.app.screen_recording = replace(self.app.screen_recording, state='Recording')
        with self.click('Close'):
            self.render_tool('recording')
        self.app._stop_input_recording.assert_called_with()
        self.app._stop_screen_recording.assert_called_with()
        self.app._close_modal.assert_called_with()

    def test_provisioning_save_apply_delete_and_wallpaper_routes(self):
        self.load_data()
        self.app._save_provisioning_profile = Mock()
        self.app._apply_provisioning_profile = Mock()
        self.app._delete_provisioning_profile = Mock()
        for label, method in (('Save', '_save_provisioning_profile'), ('Apply Profile', '_apply_provisioning_profile')):
            with self.click(label):
                self.render_tool('provisioning')
            getattr(self.app, method).assert_called_with()
        with self.click('Delete'):
            self.render_tool('provisioning')
        self.app._delete_provisioning_profile.assert_called_with('profile')
        with self.click('Browse##wallpaper_home'), patch.object(provisioning.pfd, 'open_file'):
            self.render_tool('provisioning')
        self.assertEqual(self.app.file_dialog_target, ('provision-wallpaper', 'wallpaper_home'))

    def test_workspace_forms_and_confirmations_dispatch_existing_callbacks(self):
        self.load_data()
        for method in ('_create_workspace_session', '_add_workspace_note', '_delete_workspace_session', '_delete_workspace_artifact'):
            setattr(self.app, method, Mock())
        self.app.workspace_mode = 'new-session'
        self.app.workspace_form = {'name': 'Demo', 'description': '', 'tags': ''}
        with self.click('Create'):
            self.render_tool('workspace')
        self.app._create_workspace_session.assert_called_with(self.instance)
        self.app.workspace_mode = 'new-note'
        self.app.workspace_form = {'title': 'Note', 'content': 'Text', 'tags': ''}
        with self.click('Save Note'):
            self.render_tool('workspace')
        self.app._add_workspace_note.assert_called_with()
        self.app.workspace_mode = 'delete-session'
        with self.click('Delete Session'):
            self.render_tool('workspace')
        self.app._delete_workspace_session.assert_called_with(self.app.workspace_snapshot.sessions[0])
        self.app.workspace_mode = 'delete-artifact'
        self.app.workspace_selected = self.app.workspace_artifacts[0]
        with self.click('Remove Artifact'):
            self.render_tool('workspace')
        self.app._delete_workspace_artifact.assert_called_with(self.app.workspace_selected)

    def test_syscall_controls_preserve_decoded_and_raw_views(self):
        self.load_data()
        self.app._stop_syscall_trace = Mock()
        text, tooltip = imgui.text, imgui.set_tooltip
        with patch.object(imgui, 'text', wraps=text) as rendered, patch.object(imgui, 'is_item_hovered', return_value=True), patch.object(
            imgui, 'set_tooltip', wraps=tooltip
        ) as tips:
            self.render_tool('syscalls')
        event = self.app.syscall_trace.events[0]
        rendered.assert_any_call(event.arguments_text())
        self.assertTrue(any('Raw registers' in call.args[0] for call in tips.call_args_list))
        with self.click('Pause'):
            self.render_tool('syscalls')
        self.backend.pause_syscall_trace.assert_called_with()
        self.app.syscall_trace = replace(self.app.syscall_trace, state='Paused')
        with self.click('Resume'):
            self.render_tool('syscalls')
        self.backend.resume_syscall_trace.assert_called_with()
        with self.click('Stop'):
            self.render_tool('syscalls')
        self.app._stop_syscall_trace.assert_called_with()
