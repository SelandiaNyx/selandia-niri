"""Detailed Linux inventory uses fixture proc/sys; missing readings stay unknown."""
from collections import namedtuple
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "niri/shell"))
import metrics


class DetailedMetricsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="selandia-inventory-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = 10.
        self.usage = Mock(return_value=namedtuple("Usage", "total used free")(1000, 600, 400))
        self.sampler = metrics.MetricsSampler(self.root / "proc", self.root / "sys", self.root,
            detailed=True, etc_root=self.root / "etc", pci_ids=self.root / "pci.ids", enable_nvidia=False,
            clock=lambda: self.now, disk_usage=self.usage)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_distribution_kernel_and_cpu_topology_frequency_are_real_fields(self):
        self.write("etc/os-release", 'PRETTY_NAME="Fixture Linux 1"\n')
        self.write("proc/sys/kernel/osrelease", "6.fixture")
        self.write("proc/cpuinfo", "\n\n".join(f"processor: {n}\nmodel name: Test CPU\nphysical id: 0\ncore id: {n//2}\ncpu MHz: 2400" for n in range(4)))
        values = self.sampler.sample()
        self.assertEqual(values["system"]["distribution"], "Fixture Linux 1")
        self.assertEqual(values["system"]["kernel"], "6.fixture")
        self.assertEqual(values["cpu"]["physical_cores"], 2)
        self.assertEqual(values["cpu"]["logical_threads"], 4)
        self.assertEqual(values["cpu"]["frequency_mhz"], 2400)

    def test_unknown_cpu_topology_and_frequency_are_not_zero(self):
        self.write("proc/cpuinfo", "processor: 0\nmodel name: Limited CPU\n")
        values = self.sampler.sample()
        self.assertIsNone(values["cpu"]["physical_cores"])
        self.assertIsNone(values["cpu"]["frequency_mhz"])
        self.assertIsNone(values["system"]["distribution"])
        self.assertIn(metrics.tr("Unavailable", "不可用"), metrics.detailed_sections(values)[0][1])

    def test_sysfs_frequency_uses_online_cpus_only(self):
        self.write("sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "3200000")
        self.write("sys/devices/system/cpu/cpu1/cpufreq/scaling_cur_freq", "9999999")
        self.write("sys/devices/system/cpu/cpu1/online", "0")
        self.assertEqual(self.sampler.sample()["cpu"]["frequency_mhz"], 3200)

    def test_memory_details_keep_missing_counters_unavailable(self):
        self.write("proc/meminfo", "MemTotal: 100 kB\nMemAvailable: 40 kB\nCached: 20 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB")
        values = self.sampler.sample()
        self.assertEqual(values["memory"]["cached"], 20 * 1024)
        self.assertIsNone(values["memory"]["free"])
        self.assertEqual(values["swap"]["used"], 0)

    def test_mounts_decode_spaces_skip_pseudo_filesystems_and_do_not_probe_remote(self):
        self.write("proc/self/mountinfo", "1 0 8:1 / / rw - ext4 /dev/test rw\n"
            "2 0 8:2 / /media/My\\040Disk rw - btrfs /dev/other rw\n"
            "3 0 0:1 / /proc rw - proc proc rw\n4 0 0:2 / /network rw - nfs host:/share rw\n")
        values = self.sampler.sample()
        rows = {row["mount"]: row for row in values["mounts"]}
        self.assertEqual(set(rows), {"/", "/media/My Disk", "/network"})
        self.assertEqual(rows["/media/My Disk"]["used"], 600)
        self.assertIsNone(rows["/network"]["used"])
        self.assertNotIn(Path("/network"), [call.args[0] for call in self.usage.call_args_list])

    def test_failed_mount_usage_stays_visible_as_unavailable(self):
        self.write("proc/self/mountinfo", "1 0 8:1 / /missing rw - ext4 /dev/test rw\n")
        self.usage.side_effect = OSError("gone")
        row = self.sampler.sample()["mounts"][0]
        self.assertIsNone(row["percent"])
        self.assertIsNone(row["total"])

    def test_gpu_pci_database_and_driver_do_not_require_nvidia_tools(self):
        self.write("pci.ids", "8086  Intel\n\te20b  Arc B580\n")
        self.write("sys/class/drm/card0/device/vendor", "0x8086")
        self.write("sys/class/drm/card0/device/device", "0xe20b")
        driver = self.root / "sys/bus/pci/drivers/xe"
        driver.mkdir(parents=True)
        (self.root / "sys/class/drm/card0/device/driver").symlink_to(driver)
        gpu, = self.sampler.sample()["gpus"]
        self.assertEqual(gpu["name"], "Arc B580")
        self.assertEqual(gpu["driver"], "xe")
        self.assertIsNone(gpu["percent"])

    def test_top_process_rates_warmup_and_pid_reuse(self):
        def process(ticks, start):
            fields = ["0"] * 22
            fields[0], fields[11], fields[12], fields[19], fields[21] = "R", str(ticks), "0", str(start), "25"
            self.write("proc/123/stat", "123 (App (worker)) " + " ".join(fields))
        with patch.object(metrics.os, "sysconf", side_effect=lambda key: {"SC_CLK_TCK": 100, "SC_PAGE_SIZE": 4096}[key]):
            process(100, 1)
            self.assertIsNone(self.sampler.sample()["processes"][0]["cpu_percent"])

            self.now += 2
            process(200, 1)
            row = self.sampler.sample()["processes"][0]
            self.assertEqual(row["cpu_percent"], 50)
            self.assertEqual(row["memory"], 25 * 4096)
            self.now += 2
            process(900, 2)
            self.assertIsNone(self.sampler.sample()["processes"][0]["cpu_percent"])

    def test_partial_topology_and_unreadable_sensors_are_not_fabricated(self):
        self.write("proc/cpuinfo", "processor: 0\ncore id: 0\nphysical id: 0\n\nprocessor: 1\ncore id: unknown\nphysical id: 0")
        self.write("sys/class/hwmon/hwmon0/name", "Fixture sensor")
        self.write("sys/class/hwmon/hwmon0/temp1_input", "unreadable")
        values = self.sampler.sample()
        self.assertIsNone(values["cpu"]["physical_cores"])
        self.assertIsNone(values["temperatures"][0]["celsius"])

    def test_static_inventory_is_cached_but_current_cpu_frequency_is_live(self):
        self.write("proc/cpuinfo", "processor: 0\nmodel name: Test CPU\n")
        self.write("sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "2000000")
        self.write("etc/os-release", 'PRETTY_NAME="First Linux"\n')
        with patch.object(self.sampler, '_cpu_inventory', wraps=self.sampler._cpu_inventory) as inventory:
            first = self.sampler.sample()
            self.write("sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "3000000")
            self.write("etc/os-release", 'PRETTY_NAME="Updated Linux"\n')
            self.now += 2
            second = self.sampler.sample()
            self.assertEqual(inventory.call_count, 1)
            self.assertEqual(first['cpu']['frequency_mhz'], 2000)
            self.assertEqual(second['cpu']['frequency_mhz'], 3000)
            self.assertEqual(second['system']['distribution'], 'First Linux')
            self.now += 301
            self.assertEqual(self.sampler.sample()['system']['distribution'], 'Updated Linux')
            self.assertEqual(inventory.call_count, 2)

    def test_cpu_hotplug_mask_invalidates_topology_cache_immediately(self):
        self.write("sys/devices/system/cpu/online", "0")
        self.write("sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "2000000")
        self.assertEqual(self.sampler.sample()['cpu']['logical_threads'], 1)
        self.write("sys/devices/system/cpu/online", "0-1")
        self.write("sys/devices/system/cpu/cpu1/cpufreq/scaling_cur_freq", "3000000")
        self.now += 2
        self.assertEqual(self.sampler.sample()['cpu']['logical_threads'], 2)

    def test_partition_capacity_cache_expires_and_callers_cannot_mutate_it(self):
        self.write("proc/self/mountinfo", "1 0 8:1 / / rw - ext4 /dev/test rw\n")
        first = self.sampler.sample()
        self.usage.reset_mock()
        first['mounts'][0]['total'] = -1
        self.now += 2
        second = self.sampler.sample()
        self.assertEqual(second['mounts'][0]['total'], 1000)
        self.assertEqual(self.usage.call_count, 1)  # only the live root card
        self.now += 10
        self.sampler.sample()
        self.assertEqual(self.usage.call_count, 3)

    def test_suspended_gpu_and_its_hwmon_do_not_read_wakeup_counters(self):
        self.write('sys/class/drm/card0/device/vendor', '0x8086')
        self.write('sys/class/drm/card0/device/power/runtime_status', 'suspended')
        self.write('sys/class/hwmon/hwmon0/name', 'xe')
        self.write('sys/class/hwmon/hwmon0/device/power/runtime_status', 'suspended')
        self.write('sys/class/hwmon/hwmon0/temp1_input', '40000')
        with patch.object(metrics, 'read_text', wraps=metrics.read_text) as read:
            data = self.sampler.sample()
        self.assertIsNone(data['gpus'][0]['percent'])
        self.assertEqual(data['gpus'][0]['status'], 'suspended')
        paths = [str(call.args[0]) for call in read.call_args_list]
        self.assertFalse(any(x.endswith(('temp1_input','gpu_busy_percent','mem_info_vram_used')) for x in paths))

    def test_all_unknown_hwmon_readings_still_fall_back_to_thermal_zones(self):
        self.write('sys/class/hwmon/hwmon0/name', 'unreadable sensor')
        self.write('sys/class/hwmon/hwmon0/temp1_input', 'unavailable')
        self.write('sys/class/hwmon/hwmon1/name', 'xe')
        self.write('sys/class/hwmon/hwmon1/device/power/runtime_status', 'suspended')
        self.write('sys/class/hwmon/hwmon1/temp1_input', '99000')
        self.write('sys/class/thermal/thermal_zone0/type', 'cpu-thermal')
        self.write('sys/class/thermal/thermal_zone0/temp', '42000')
        readings = self.sampler._temperatures()
        self.assertEqual(readings, [
            {'name': 'unreadable sensor · temp1_input', 'celsius': None},
            {'name': 'xe', 'celsius': None},
            {'name': 'cpu-thermal', 'celsius': 42.0},
        ])

    def test_drm_client_sampling_is_detailed_only_and_preserves_coverage(self):
        address = '0000:03:00.0'
        device = self.root / 'sys/devices' / address
        device.mkdir(parents=True)
        (device / 'vendor').write_text('0x8086')
        driver = self.root / 'sys/bus/pci/drivers/xe'
        driver.mkdir(parents=True)
        (device / 'driver').symlink_to(driver)
        card = self.root / 'sys/class/drm/card0'
        card.mkdir(parents=True)
        (card / 'device').symlink_to(device)
        with patch('gpu_metrics.DrmClientSampler') as create:
            create.return_value.sample.return_value = {address: {
                'percent': 12.5, 'engine_percent': {'render': 12.5},
                'source': 'drm-fdinfo', 'coverage': 'readable-clients', 'status': 'available'}}
            self.sampler.detailed = False
            self.sampler.sample()
            create.assert_not_called()
            self.sampler.detailed = True
            gpu, = self.sampler.sample()['gpus']
            self.assertEqual(gpu['percent'], 12.5)
            self.assertEqual(gpu['source'], 'Intel')
            self.assertEqual(gpu['utilization_source'], 'drm-fdinfo')
            self.assertEqual(gpu['coverage'], 'readable-clients')
            self.assertIn(metrics.tr('readable clients', '可读客户端'), metrics.gpu_activity_text(gpu))
            self.sampler.prime()
            create.return_value.reset.assert_called_once_with()

    def test_gpu_warmup_and_sleep_are_not_rendered_as_zero_percent(self):
        for status in ('warmup', 'suspended', 'unreadable', 'no-clients'):
            self.assertNotIn('0%', metrics.gpu_activity_text({'status': status, 'percent': None}))

    def test_dual_intel_xe_power_clocks_and_i915_rc6_whole_device_utilization(self):
        # Card 0: discrete Intel Arc B580 (xe) with clocks, fan, and energy1_input (uJ)
        xe_dev = self.root / 'sys/bus/pci/devices/0000:03:00.0'
        xe_dev.mkdir(parents=True)
        (xe_dev / 'vendor').write_text('0x8086')
        (xe_dev / 'device').write_text('0xe20b')
        (xe_dev / 'power').mkdir()
        (xe_dev / 'power/runtime_status').write_text('active')
        xe_drv = self.root / 'sys/bus/pci/drivers/xe'
        xe_drv.mkdir(parents=True)
        (xe_dev / 'driver').symlink_to(xe_drv)
        (xe_dev / 'tile0/gt0/freq0').mkdir(parents=True)
        (xe_dev / 'tile0/gt0/freq0/act_freq').write_text('1550')
        (xe_dev / 'tile0/gt0/freq0/rp0_freq').write_text('2850')
        (xe_dev / 'hwmon/hwmon1').mkdir(parents=True)
        (xe_dev / 'hwmon/hwmon1/energy1_label').write_text('card')
        (xe_dev / 'hwmon/hwmon1/energy1_input').write_text('100000000')
        (xe_dev / 'hwmon/hwmon1/fan1_input').write_text('1200')
        (xe_dev / 'hwmon/hwmon1/temp2_input').write_text('46000')
        card0 = self.root / 'sys/class/drm/card0'
        card0.mkdir(parents=True)
        (card0 / 'device').symlink_to(xe_dev)

        # Card 1: integrated Intel Arrow Lake (i915) with multi-GT RC6 counters and act_freq=0 in RC6
        i915_dev = self.root / 'sys/bus/pci/devices/0000:00:02.0'
        i915_dev.mkdir(parents=True)
        (i915_dev / 'vendor').write_text('0x8086')
        (i915_dev / 'device').write_text('0x7d67')
        (i915_dev / 'power').mkdir()
        (i915_dev / 'power/runtime_status').write_text('active')
        i915_drv = self.root / 'sys/bus/pci/drivers/i915'
        i915_drv.mkdir(parents=True)
        (i915_dev / 'driver').symlink_to(i915_drv)
        card1 = self.root / 'sys/class/drm/card1'
        (card1 / 'gt/gt0').mkdir(parents=True)
        (card1 / 'gt/gt1').mkdir(parents=True)
        (card1 / 'device').symlink_to(i915_dev)
        (card1 / 'gt/gt0/rps_act_freq_mhz').write_text('0')
        (card1 / 'gt/gt0/rps_cur_freq_mhz').write_text('550')
        (card1 / 'gt/gt0/rps_RP0_freq_mhz').write_text('2000')
        (card1 / 'gt/gt0/rc6_residency_ms').write_text('10000')
        (card1 / 'gt/gt1/rc6_residency_ms').write_text('20000')

        self.write('pci.ids', '8086  Intel\n\te20b  Arc B580\n\t7d67  Arrow Lake-S [Intel Graphics]\n')

        # Prime sets baselines so the very next sample computes live watts & i915 RC6 utilization.
        self.sampler.prime()
        self.now += 2.0
        (xe_dev / 'hwmon/hwmon1/energy1_input').write_text('180000000')  # +80 J over 2 s = 40.0 W
        (card1 / 'gt/gt0/rc6_residency_ms').write_text('11500')         # 1500/2000 ms idle => 25.0% active
        (card1 / 'gt/gt1/rc6_residency_ms').write_text('22000')         # 2000/2000 ms idle => 0.0% active

        gpus = {g['card']: g for g in self.sampler.sample()['gpus']}
        dgpu, igpu = gpus['card0'], gpus['card1']

        self.assertEqual(dgpu['role'], 'dgpu')
        self.assertEqual(dgpu['freq_mhz'], 1550)
        self.assertEqual(dgpu['max_freq_mhz'], 2850)
        self.assertEqual(dgpu['fan_rpm'], 1200)
        self.assertAlmostEqual(dgpu['power_w'], 40.0)
        self.assertEqual(dgpu['temperature'], 46.0)

        self.assertEqual(igpu['role'], 'igpu')
        self.assertEqual(igpu['freq_mhz'], 550)  # cur_freq fallback avoids RC6 0 MHz flicker
        self.assertEqual(igpu['max_freq_mhz'], 2000)
        self.assertAlmostEqual(igpu['percent'], 25.0)
        self.assertEqual(igpu['utilization_source'], 'i915-rc6')
        self.assertEqual(igpu['coverage'], 'whole-device')
        self.assertEqual(igpu['rc6_gt_percent'], {'gt0': 25.0, 'gt1': 0.0})
        self.assertIn('RC6', metrics.gpu_activity_text(igpu))

    def test_system_page_dual_gpu_cards_render_and_preserve_sparkline_history(self):
        import gi
        gi.require_version('Gtk', '3.0')
        from gi.repository import Gtk
        if not Gtk.init_check([])[0]:
            self.skipTest('No display available for GTK3 widget test')

        import panel_system

        class FakeSystemHost(panel_system.SystemPage):
            panel_width = 1280
            alive = True
            pending = set()
            metrics_tick_source = None
            routed = None

            def work(self, fn, done=None, err=None, commit=False):
                pass

            def feedback(self, msg, error=False):
                pass

            def launch_external(self, cmd):
                self.last_cmd = cmd

            def select_control_tab(self, tab, focus=False, subtab=None):
                self.routed = (tab, subtab)

            def page_visible(self, name):
                return True

        host = FakeSystemHost()
        host._build_system()
        payload = {
            'cpu_percent': 18.0,
            'cpu': {'frequency_mhz': 3600.0},
            'load_average': [0.8, 0.7, 0.6],
            'memory': {'used': 8 * 1024 ** 3, 'total': 32 * 1024 ** 3, 'percent': 25.0},
            'disk': {'used': 100 * 1024 ** 3, 'total': 500 * 1024 ** 3, 'free': 400 * 1024 ** 3, 'percent': 20.0},
            'network': {'interface': 'eth0', 'down_bps': 1024, 'up_bps': 512},
            'uptime_seconds': 3600,
            'temperatures': [{'name': 'coretemp · Package id 0', 'celsius': 45.0}],
            'gpus': [
                {
                    'card': 'card1', 'pci_address': '0000:00:02.0', 'role': 'igpu',
                    'name': 'Arrow Lake-S [Intel Graphics]', 'driver': 'i915',
                    'percent': 26.0, 'freq_mhz': 550, 'max_freq_mhz': 2000,
                    'utilization_source': 'i915-rc6', 'coverage': 'whole-device',
                    'status': 'available', 'rc6_gt_percent': {'gt0': 26.0, 'gt1': 0.0},
                },
                {
                    'card': 'card0', 'pci_address': '0000:03:00.0', 'role': 'dgpu',
                    'name': 'Battlemage G21 [Arc B580]', 'driver': 'xe',
                    'percent': 19.0, 'freq_mhz': 1400, 'max_freq_mhz': 2850,
                    'temperature': 44.0, 'power_w': 38.5, 'fan_rpm': 0,
                    'utilization_source': 'drm-fdinfo', 'coverage': 'readable-clients',
                    'status': 'available', 'engine_percent': {'rcs': 19.0, 'vcs': 5.0},
                },
            ],
        }
        host.apply_metrics(payload)
        self.assertTrue(host.gpu_live_section.get_visible())
        self.assertEqual(host._gpu_card_order, ('0000:03:00.0', '0000:00:02.0'))
        dgpu_widgets = host._gpu_cards['0000:03:00.0']
        igpu_widgets = host._gpu_cards['0000:00:02.0']
        self.assertEqual(dgpu_widgets['value'].get_text(), '19%')
        self.assertIn('38.5 W', dgpu_widgets['stats'].get_text())
        self.assertEqual(igpu_widgets['value'].get_text(), '26%')
        self.assertIn('GT0 26%', igpu_widgets['detail'].get_text())

        # Second tick must reuse existing Sparkline widgets (history grows to 2 points).
        payload['gpus'][0]['percent'] = 31.0
        host.apply_metrics(payload)
        self.assertIs(host._gpu_cards['0000:00:02.0']['spark'], igpu_widgets['spark'])
        self.assertEqual(list(igpu_widgets['spark']._points), [26.0, 31.0])
        self.assertEqual(igpu_widgets['value'].get_text(), '31%')
