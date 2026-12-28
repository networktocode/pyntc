import logging
import os
import time
import unittest

import mock
import pytest
from netmiko.base_connection import SecretsFilter

from pyntc.devices import IOSDevice
from pyntc.devices import ios_device as ios_module
from pyntc.devices.base_device import RollbackError
from pyntc.errors import NotEnoughFreeSpaceError
from pyntc.utils.models import FileCopyModel

from .device_mocks.ios import send_command, send_command_expect

BOOT_IMAGE = "c3560-advipservicesk9-mz.122-44.SE.bin"
BOOT_OPTIONS_PATH = "pyntc.devices.ios_device.IOSDevice.boot_options"
DEVICE_FACTS = {
    "version": "15.1(3)T4",
    "hostname": "rtr2811",
    "uptime": "2 weeks, 4 days, 18 hours, 59 minutes",
    "running_image": "c2800nm-adventerprisek9_ivs_li-mz.151-3.T4.bin",
    "hardware": "2811",
    "serial": "",
    "config_register": "0x2102",
}
RECENT_UPTIME_DEVICE_FACTS = {
    "version": "15.1(3)T4",
    "hostname": "rtr2811",
    "uptime": "9 minutes",
    "running_image": "c2800nm-adventerprisek9_ivs_li-mz.151-3.T4.bin",
    "hardware": "2811",
    "serial": "",
    "config_register": "0x2102",
}
SHOW_BOOT_VARIABLE = (
    "Current Boot Variables:\n"
    "BOOT variable = flash:/cat3k_caa-universalk9.16.11.03a.SPA.bin;\n\n"
    "Boot Variables on next reload:\n"
    f"BOOT variable = flash:/{BOOT_IMAGE};\n"
    "Manual Boot = no\n"
    "Enable Break = no\n"
    "Boot Mode = DEVICE\n"
    "iPXE Timeout = 0"
)


SHOW_BOOT_PATH_LIST = (
    f"BOOT path-list      : {BOOT_IMAGE}\n"
    "Config file         : flash:/config.text\n"
    "Private Config file : flash:/private-config.text\n"
    "Enable Break        : yes\n"
    "Manual Boot         : no\n"
    "Allow Dev Key         : yes\n"
    "HELPER path-list    :  \n"
    "Auto upgrade        : yes\n"
    "Auto upgrade path   :  \n"
    "Boot optimization   : disabled\n"
    "NVRAM/Config file\n"
    "      buffer size:   524288\n"
    "Timeout for Config\n"
    "          Download:    0 seconds\n"
    "Config Download\n"
    "      via DHCP:       disabled (next boot: disabled)"
)


class TestIOSDevice(unittest.TestCase):
    @mock.patch.object(IOSDevice, "open")
    @mock.patch.object(IOSDevice, "close")
    @mock.patch("netmiko.cisco.cisco_ios.CiscoIosSSH", autospec=True)
    def setUp(self, mock_miko, mock_close, mock_open):
        self.device = IOSDevice("host", "user", "pass")

        mock_miko.send_command_timing.side_effect = send_command
        mock_miko.send_command_expect.side_effect = send_command_expect
        # Match a real connection, whose filter is seeded with the device password.
        mock_miko._secrets_filter = SecretsFilter(no_log={"password": "pass"})
        self.device.native = mock_miko

    def tearDown(self):
        # Reset the mock so we don't have transient test effects
        self.device.native.reset_mock()

    def test_port(self):
        self.assertEqual(self.device.port, 22)

    def test_bad_show(self):
        command = "show microsoft"
        self.device.native.send_command.return_value = "Error: Microsoft"
        with self.assertRaises(ios_module.CommandError):
            self.device.show(command)

    def test_bad_show_list(self):
        commands = ["show badcommand", "show clock"]
        results = ["Error: badcommand", "14:31:57.089 PST Tue Feb 10 2008"]

        self.device.native.send_command.side_effect = results

        with self.assertRaisesRegex(ios_module.CommandListError, "show badcommand"):
            self.device.show(commands)

    def test_save(self):
        result = self.device.save()
        self.assertTrue(result)
        self.device.native.send_command_timing.assert_any_call("copy running-config startup-config")

    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    def test_file_copy_remote_exists(self, mock_ft):
        self.device.native.send_command.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value
        mock_ft_instance.check_file_exists.return_value = True
        mock_ft_instance.compare_md5.return_value = True

        result = self.device.file_copy_remote_exists("source_file")

        self.assertTrue(result)

    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    def test_file_copy_remote_exists_bad_md5(self, mock_ft):
        self.device.native.send_command_timing.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value
        mock_ft_instance.check_file_exists.return_value = True
        mock_ft_instance.compare_md5.return_value = False

        result = self.device.file_copy_remote_exists("source_file")

        self.assertFalse(result)

    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    def test_file_copy_remote_exists_not(self, mock_ft):
        self.device.native.send_command_timing.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value
        mock_ft_instance.check_file_exists.return_value = False
        mock_ft_instance.compare_md5.return_value = True

        result = self.device.file_copy_remote_exists("source_file")

        self.assertFalse(result)

    @mock.patch.object(IOSDevice, "get_local_checksum")
    @mock.patch.object(IOSDevice, "verify_file")
    @mock.patch.object(IOSDevice, "_check_free_space")
    @mock.patch("pyntc.devices.ios_device.os.path.getsize", return_value=1024)
    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    @mock.patch.object(IOSDevice, "open")
    def test_file_copy(
        self, mock_open, mock_ft, _mock_getsize, _mock_check_space, mock_verify_file, mock_get_local_checksum
    ):
        self.device.native.send_command.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"

        mock_ft_instance = mock_ft.return_value
        mock_verify_file.side_effect = [False, True]
        mock_get_local_checksum.return_value = "dummy_checksum"
        self.device.file_copy("path/to/source_file")

        mock_ft.assert_called_with(self.device.native, "path/to/source_file", "source_file", file_system="flash:")
        mock_ft_instance.enable_scp.assert_any_call()
        mock_ft_instance.establish_scp_conn.assert_any_call()
        mock_ft_instance.transfer_file.assert_any_call()
        mock_open.assert_called_once()

    @mock.patch.object(IOSDevice, "get_local_checksum")
    @mock.patch.object(IOSDevice, "verify_file")
    @mock.patch.object(IOSDevice, "_check_free_space")
    @mock.patch("pyntc.devices.ios_device.os.path.getsize", return_value=1024)
    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    @mock.patch.object(IOSDevice, "open")
    def test_file_copy_different_dest(
        self, mock_open, mock_ft, _mock_getsize, _mock_check_space, mock_verify_file, mock_get_local_checksum
    ):
        self.device.native.send_command_timing.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value

        mock_verify_file.side_effect = [False, True]
        self.device.file_copy("source_file", "dest_file")

        mock_ft.assert_called_with(self.device.native, "source_file", "dest_file", file_system="flash:")
        mock_ft_instance.enable_scp.assert_any_call()
        mock_ft_instance.establish_scp_conn.assert_any_call()
        mock_ft_instance.transfer_file.assert_any_call()
        mock_open.assert_called_once()

    @mock.patch.object(IOSDevice, "get_local_checksum")
    @mock.patch.object(IOSDevice, "verify_file")
    @mock.patch.object(IOSDevice, "_check_free_space")
    @mock.patch("pyntc.devices.ios_device.os.path.getsize", return_value=1024)
    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    @mock.patch.object(IOSDevice, "open")
    def test_file_copy_fail(
        self, mock_open, mock_ft, _mock_getsize, _mock_check_space, mock_verify_file, mock_get_local_checksum
    ):
        self.device.native.send_command_timing.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value
        mock_ft_instance.transfer_file.side_effect = Exception
        mock_verify_file.return_value = False

        with self.assertRaises(ios_module.FileTransferError):
            self.device.file_copy("source_file")

        mock_open.assert_not_called()

    @mock.patch.object(IOSDevice, "get_local_checksum")
    @mock.patch.object(IOSDevice, "verify_file")
    @mock.patch.object(IOSDevice, "_check_free_space")
    @mock.patch("pyntc.devices.ios_device.os.path.getsize", return_value=1024)
    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    @mock.patch.object(IOSDevice, "open")
    def test_file_copy_socket_closed_good_md5(
        self, mock_open, mock_ft, _mock_getsize, _mock_check_space, mock_verify_file, mock_get_local_checksum
    ):
        self.device.native.send_command_timing.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value
        mock_ft_instance.transfer_file.side_effect = OSError
        mock_verify_file.side_effect = [False, True]
        mock_ft_instance.compare_md5.return_value = True

        self.device.file_copy("path/to/source_file")

        mock_ft.assert_called_with(self.device.native, "path/to/source_file", "source_file", file_system="flash:")
        mock_ft_instance.enable_scp.assert_any_call()
        mock_ft_instance.establish_scp_conn.assert_any_call()
        mock_ft_instance.transfer_file.assert_any_call()
        mock_ft_instance.compare_md5.assert_has_calls([mock.call()])
        mock_open.assert_called_once()

    @mock.patch.object(IOSDevice, "get_local_checksum")
    @mock.patch.object(IOSDevice, "verify_file")
    @mock.patch.object(IOSDevice, "_check_free_space")
    @mock.patch("pyntc.devices.ios_device.os.path.getsize", return_value=1024)
    @mock.patch("pyntc.devices.ios_device.FileTransfer", autospec=True)
    @mock.patch.object(IOSDevice, "open")
    def test_file_copy_fail_socket_closed_bad_md5(
        self, mock_open, mock_ft, _mock_getsize, _mock_check_space, mock_verify_file, mock_get_local_checksum
    ):
        self.device.native.send_command_timing.side_effect = None
        self.device.native.send_command.return_value = "flash: /dev/null"
        mock_ft_instance = mock_ft.return_value
        mock_ft_instance.transfer_file.side_effect = OSError
        mock_ft_instance.check_file_exists.return_value = False
        mock_verify_file.return_value = False
        mock_get_local_checksum.return_value = "dummy_checksum"
        mock_ft_instance.compare_md5.return_value = False

        with self.assertRaises(ios_module.SocketClosedError):
            self.device.file_copy("source_file")

        mock_ft_instance.compare_md5.assert_called_once()
        mock_open.assert_not_called()

    def test_reboot(self):
        self.device.reboot()
        self.device.native.send_command_timing.assert_any_call("reload")

    @mock.patch.object(IOSDevice, "_get_file_system", return_value="bootflash:")
    def test_boot_options_show_bootvar(self, mock_boot):
        self.device.native.send_command.side_effect = None
        self.device.native.send_command.return_value = f"BOOT variable = bootflash:{BOOT_IMAGE}"
        boot_options = self.device.boot_options
        self.assertEqual(boot_options, {"sys": BOOT_IMAGE})
        self.device.native.send_command.assert_called_with("show bootvar")

    @mock.patch.object(IOSDevice, "_get_file_system", return_value="bootflash:")
    def test_boot_options_show_run(self, mock_boot):
        results = [
            ios_module.CommandError("show bootvar", "fail"),
            ios_module.CommandError("show boot", "fail"),
            "boot system flash:c3560-advipservicesk9-mz.122-44.SE.bin",
        ]
        self.device.native.send_command.side_effect = results
        boot_options = self.device.boot_options
        self.assertEqual(boot_options, {"sys": BOOT_IMAGE})
        self.device.native.send_command.assert_called_with("show run | inc boot")

    @mock.patch.object(IOSDevice, "_get_file_system", return_value="flash:")
    def test_rollback(self, mock_boot):
        self.device.rollback("good_checkpoint")
        self.device.native.send_command.assert_called_with("configure replace flash:good_checkpoint force")

    def test_bad_rollback(self):
        # TODO: change to what the protocol would return
        self.device.native.send_command.return_value = "Error: rollback unsuccessful"
        with self.assertRaises(RollbackError):
            self.device.rollback("bad_checkpoint")

    def test_checkpoint(self):
        self.device.checkpoint("good_checkpoint")
        self.device.native.send_command_timing.assert_any_call("copy running-config good_checkpoint")

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_uptime(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        uptime = self.device.uptime
        assert uptime == 413940

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_uptime_string(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        uptime_string = self.device.uptime_string
        assert uptime_string == "04:18:59:00"
        assert self.device._has_reload_happened_recently() is False

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_uptime_nine_minutes_string(self, mock_raw_version_data):
        mock_raw_version_data.return_value = RECENT_UPTIME_DEVICE_FACTS
        uptime_string = self.device.uptime_string
        assert uptime_string == "00:00:09:00"
        assert self.device._has_reload_happened_recently() is True

    def test_vendor(self):
        vendor = self.device.vendor
        assert vendor == "cisco"

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_os_version(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        os_version = self.device.os_version
        assert os_version == "15.1(3)T4"

    @mock.patch.object(IOSDevice, "_interfaces_detailed_list", autospec=True)
    def test_interfaces(self, mock_get_intf_list):
        expected = [{"intf": "FastEthernet0/0"}, {"intf": "FastEthernet0/1"}]
        mock_get_intf_list.return_value = expected
        interfaces = self.device.interfaces
        assert interfaces == ["FastEthernet0/0", "FastEthernet0/1"]

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_hostname(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        hostname = self.device.hostname
        assert hostname == "rtr2811"

    def test_fqdn(self):
        fqdn = self.device.fqdn
        assert fqdn == "N/A"

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_serial_number(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        serial_number = self.device.serial_number
        assert serial_number == ""

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_model(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        model = self.device.model
        assert model == "2811"

    @mock.patch.object(IOSDevice, "_raw_version_data", autospec=True)
    def test_config_register(self, mock_raw_version_data):
        mock_raw_version_data.return_value = DEVICE_FACTS
        config_register = self.device.config_register
        assert config_register == "0x2102"

    def test_running_config(self):
        expected = self.device.show("show running-config")
        self.assertEqual(self.device.running_config, expected)

    def test_starting_config(self):
        expected = self.device.show("show startup-config")
        self.assertEqual(self.device.startup_config, expected)

    def test_enable_from_disable(self):
        self.device.native.check_enable_mode.return_value = False
        self.device.native.check_config_mode.return_value = False
        self.device.enable()
        self.device.native.check_enable_mode.assert_called()
        self.device.native.enable.assert_called()
        self.device.native.check_config_mode.assert_called()
        self.device.native.exit_config_mode.assert_not_called()

    def test_enable_from_enable(self):
        self.device.native.check_enable_mode.return_value = True
        self.device.native.check_config_mode.return_value = False
        self.device.enable()
        self.device.native.check_enable_mode.assert_called()
        self.device.native.enable.assert_not_called()
        self.device.native.check_config_mode.assert_called()
        self.device.native.exit_config_mode.assert_not_called()

    def test_enable_from_config(self):
        self.device.native.check_enable_mode.return_value = True
        self.device.native.check_config_mode.return_value = True
        self.device.enable()
        self.device.native.check_enable_mode.assert_called()
        self.device.native.enable.assert_not_called()
        self.device.native.check_config_mode.assert_called()
        self.device.native.exit_config_mode.assert_called()

    @mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock, return_value=False)
    @mock.patch.object(IOSDevice, "_image_booted", side_effect=[False, True])
    @mock.patch.object(IOSDevice, "set_boot_options")
    @mock.patch.object(IOSDevice, "reboot")
    @mock.patch.object(IOSDevice, "_wait_for_device_reboot")
    def test_install_os(self, mock_wait, mock_reboot, mock_set_boot, mock_image_booted, mock_install_mode):
        state = self.device.install_os(BOOT_IMAGE)
        mock_set_boot.assert_called()
        mock_reboot.assert_called()
        mock_wait.assert_called()
        self.assertEqual(state, True)

    @mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock, return_value=False)
    @mock.patch.object(IOSDevice, "_image_booted", side_effect=[True])
    @mock.patch.object(IOSDevice, "set_boot_options")
    @mock.patch.object(IOSDevice, "reboot")
    @mock.patch.object(IOSDevice, "_wait_for_device_reboot")
    def test_install_os_already_installed(
        self, mock_wait, mock_reboot, mock_set_boot, mock_image_booted, mock_install_mode
    ):
        state = self.device.install_os(BOOT_IMAGE)
        mock_image_booted.assert_called_once()
        mock_set_boot.assert_not_called()
        mock_reboot.assert_not_called()
        mock_wait.assert_not_called()
        self.assertEqual(state, False)

    @mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock, return_value=False)
    @mock.patch.object(IOSDevice, "_image_booted", side_effect=[False, False])
    @mock.patch.object(IOSDevice, "set_boot_options")
    @mock.patch.object(IOSDevice, "reboot")
    @mock.patch.object(IOSDevice, "_wait_for_device_reboot")
    @mock.patch.object(IOSDevice, "_raw_version_data")
    def test_install_os_error(
        self, mock_wait, mock_reboot, mock_set_boot, mock_image_booted, mock_raw_version_data, mock_install_mode
    ):
        mock_raw_version_data.return_value = DEVICE_FACTS
        self.assertRaises(ios_module.OSInstallError, self.device.install_os, BOOT_IMAGE)

    @mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock, return_value=True)
    @mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
    @mock.patch.object(IOSDevice, "_image_booted", side_effect=[False, True])
    @mock.patch.object(IOSDevice, "set_boot_options")
    @mock.patch.object(IOSDevice, "show")
    @mock.patch.object(IOSDevice, "reboot")
    @mock.patch.object(IOSDevice, "_wait_for_device_reboot")
    @mock.patch.object(IOSDevice, "_raw_version_data")
    def test_install_os_not_enough_space(
        self,
        mock_raw_version_data,
        mock_wait,
        mock_reboot,
        mock_show,
        mock_set_boot,
        mock_image_booted,
        mock_os_version,
        mock_install_mode,
    ):
        mock_raw_version_data.return_value = DEVICE_FACTS
        mock_os_version.return_value = "17.4.3"
        mock_show.return_value = "FAILED: There is not enough free disk available to perform this operation on switch 1. At least 1276287 KB of free disk is required"
        self.assertRaises(ios_module.OSInstallError, self.device.install_os, image_name=BOOT_IMAGE)
        mock_wait.assert_not_called()
        mock_reboot.assert_not_called()

    def test_get_local_checksum(self):
        # Create a temporary file with known content
        test_file_path = "test_file.txt"
        test_content = "This is a test file for checksum."
        with open(test_file_path, "w") as f:
            f.write(test_content)

        import hashlib

        with self.subTest("Test get_local_checksum returns correct md5 checksum"):
            expected_checksum = hashlib.md5(test_content.encode()).hexdigest()
            actual_checksum = self.device.get_local_checksum(test_file_path)
            self.assertEqual(actual_checksum, expected_checksum)

        with self.subTest("Test get_local_checksum returns correct sha512 checksum"):
            expected_checksum = hashlib.sha512(test_content.encode()).hexdigest()
            actual_checksum = self.device.get_local_checksum(test_file_path, hashing_algorithm="sha512")
            self.assertEqual(actual_checksum, expected_checksum)

        with self.subTest("Test get_local_checksum with add_newline=True"):
            expected_checksum = hashlib.md5((test_content + "\n").encode()).hexdigest()
            actual_checksum = self.device.get_local_checksum(test_file_path, add_newline=True)
            self.assertEqual(actual_checksum, expected_checksum)

        with self.subTest("Test get_local_checksum with invalid hashing algorithm"):
            with self.assertRaises(ValueError):
                self.device.get_local_checksum(test_file_path, hashing_algorithm="invalid_algo")

        # Clean up the temporary file
        os.remove(test_file_path)

    def test_check_file_exists(self):
        with self.subTest("Test check_file_exists returns True when file exists"):
            self.device.native.send_command_expect.side_effect = None
            self.device.native.send_command.return_value = "Directory of flash:/file.txt\n"
            self.assertTrue(self.device.check_file_exists("file.txt", file_system="flash:"))

        with self.subTest("Test check_file_exists returns False when file does not exist"):
            self.device.native.send_command_expect.side_effect = None
            self.device.native.send_command.return_value = "%Error opening flash:/file.txt\n"
            self.assertFalse(self.device.check_file_exists("file.txt", file_system="flash:"))

    def test_get_remote_checksum(self):
        with self.subTest("Test get_remote_checksum returns correct md5 checksum"):
            self.device.native.send_command_timing.side_effect = None
            self.device.native.send_command_timing.return_value = "MD5 (flash:/file.txt) = dummy_checksum"
            self.assertEqual(self.device.get_remote_checksum("file.txt", file_system="flash:"), "dummy_checksum")

        with self.subTest("Test get_remote_checksum uses default read_timeout"):
            self.device.native.send_command_timing.assert_called_with("verify /md5 flash:/file.txt", read_timeout=900)

        with self.subTest("Test get_remote_checksum with custom read_timeout"):
            self.device.get_remote_checksum("file.txt", file_system="flash:", read_timeout=1800)
            self.device.native.send_command_timing.assert_called_with("verify /md5 flash:/file.txt", read_timeout=1800)

        with self.subTest("Test get_remote_checksum with invalid hashing algorithm"):
            with self.assertRaises(ValueError):
                self.device.get_remote_checksum("file.txt", hashing_algorithm="invalid_algo", file_system="flash:")

        with self.subTest("Test get_remote_checksum raises CommandError when checksum is unparsable"):
            self.device.native.send_command_timing.return_value = "truncated output with no checksum"
            with self.assertRaises(ios_module.CommandError):
                self.device.get_remote_checksum("file.txt", file_system="flash:")

    @mock.patch.object(IOSDevice, "compare_file_checksum", return_value=True)
    @mock.patch.object(IOSDevice, "check_file_exists", return_value=True)
    def test_verify_file_forwards_read_timeout(self, mock_exists, mock_compare):
        self.assertTrue(self.device.verify_file("dummy_checksum", "file.txt", file_system="flash:", read_timeout=1800))
        mock_compare.assert_called_with("dummy_checksum", "file.txt", "md5", file_system="flash:", read_timeout=1800)

    def test_get_free_space(self):
        self.device.native.send_command.return_value = "16777216 bytes total (1592488 bytes free)"
        self.assertEqual(self.device._get_free_space(file_system="flash:"), 1592488)

    def test_get_free_space_raises_when_unparsable(self):
        self.device.native.send_command.return_value = "Directory of flash:/\nUnable to read totals"
        with self.assertRaises(ios_module.CommandError):
            self.device._get_free_space(file_system="flash:")

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_success(self, mock_verify):
        # Setup file model
        src = FileCopyModel(
            download_url="sftp://user:test@1.1.1.1/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
        )
        self.assertEqual(src.clean_url, "sftp://1.1.1.1/test.bin")
        self.assertEqual(src.username, "user")
        self.assertEqual(src.token, "test")

        # Scenario: First verify_file fails (needs copy), second verify_file succeeds (copy worked)
        mock_verify.side_effect = [False, True]

        # Simulate the prompt sequence:
        # 1. Initial command -> gets "Address or name of remote host"
        # 2. Responds with "" -> gets "Copy complete"
        self.device.native.send_command.side_effect = [
            "Address or name of remote host [1.1.1.1]?",
            "Source username?",
            "Password:",
            "123456 bytes copied in 10.2 secs. Copy complete.",
        ]
        self.device.native.find_prompt.return_value = "Router#"

        with self.subTest("Test successful copy with interactive prompts"):
            self.device.remote_file_copy(src, dest="test.bin", file_system="flash:")

            # Verify the command sent was correct
            self.device.native.send_command.assert_any_call(
                "copy sftp://1.1.1.1/test.bin flash:test.bin", expect_string=mock.ANY, read_timeout=900
            )
            self.device.native.send_command.assert_has_calls(
                [
                    mock.call("copy sftp://1.1.1.1/test.bin flash:test.bin", expect_string=mock.ANY, read_timeout=900),
                    mock.call(
                        "", expect_string=mock.ANY, read_timeout=900, cmd_verify=True
                    ),  # Respond to "Address or name of remote host"
                    mock.call(
                        "user", expect_string=mock.ANY, read_timeout=900, cmd_verify=True
                    ),  # Respond to "Source username?"
                    mock.call(
                        "test", expect_string=mock.ANY, read_timeout=900, cmd_verify=False
                    ),  # Respond to "Password:"
                ]
            )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_no_dest(self, mock_verify):
        # Setup file model
        src = FileCopyModel(
            download_url="sftp://1.1.1.1/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=300,
        )
        self.assertEqual(src.clean_url, src.download_url)
        self.assertIsNone(src.username)
        self.assertIsNone(src.token)

        # Scenario: First verify_file fails (needs copy), second verify_file succeeds (copy worked)
        mock_verify.side_effect = [False, True]

        # Simulate the prompt sequence:
        # 1. Initial command -> gets "Address or name of remote host"
        # 2. Responds with "" -> gets "Copy complete"
        self.device.native.send_command.side_effect = [
            "Address or name of remote host [1.1.1.1]?",
            "123456 bytes copied in 10.2 secs. Copy complete.",
        ]
        self.device.native.find_prompt.return_value = "Router#"

        with self.subTest("Test successful copy with interactive prompts"):
            self.device.remote_file_copy(src, file_system="flash:")

            # Verify the command sent was correct
            self.device.native.send_command.assert_has_calls(
                [
                    mock.call("copy sftp://1.1.1.1/test.bin flash:test.bin", expect_string=mock.ANY, read_timeout=300),
                    mock.call(
                        "", expect_string=mock.ANY, read_timeout=300, cmd_verify=True
                    ),  # Respond to "Address or name of remote host"
                ]
            )

    def test_remote_file_copy_type_error(self):
        with self.subTest("Test raises TypeError if src is not FileCopyModel"):
            with self.assertRaises(TypeError):
                self.device.remote_file_copy("not_a_model")

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_failure_on_error_output(self, mock_verify):
        # Setup file model
        src = FileCopyModel(
            download_url="tftp://1.1.1.1/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
        )
        mock_verify.return_value = False
        self.device.native.find_prompt.return_value = "Router#"

        # Simulate a network error returned by the device
        self.device.native.send_command.return_value = "%Error opening tftp://1.1.1.1/test.bin (Timed out)"

        with self.subTest("Test raises FileTransferError when device returns Error string"):
            from pyntc.errors import FileTransferError

            with self.assertRaises(FileTransferError):
                self.device.remote_file_copy(src)

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_raises_not_enough_free_space(self, mock_verify):
        src = FileCopyModel(
            download_url="http://1.1.1.1/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            file_size=2,
            file_size_unit="gigabytes",
        )
        mock_verify.return_value = False
        self.device.native.send_command.return_value = "16777216 bytes total (1592488 bytes free)"

        with self.assertRaises(NotEnoughFreeSpaceError):
            self.device.remote_file_copy(src, file_system="flash:")

        assert not any(
            "copy " in str(call.kwargs.get("command_string", call.args[0] if call.args else ""))
            for call in self.device.native.send_command.call_args_list
        )

    @mock.patch.object(IOSDevice, "verify_file")
    @mock.patch.object(IOSDevice, "_check_free_space")
    def test_remote_file_copy_skips_space_check_when_file_size_omitted(self, mock_check_free_space, mock_verify):
        src = FileCopyModel(
            download_url="sftp://1.1.1.1/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=300,
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.side_effect = [
            "Address or name of remote host [1.1.1.1]?",
            "123456 bytes copied in 10.2 secs. Copy complete.",
        ]
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        mock_check_free_space.assert_not_called()
        self.device.native.send_command.assert_called()

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_embeds_credentials(self, mock_verify):
        """IOS reads FTP credentials from the URL and never prompts for them."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="ntc",
            token="ntc1234",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://ntc:ntc1234@10.1.100.220/IOS-XE/test.bin flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_without_credentials_keeps_bare_url(self, mock_verify):
        """A model with no username sends the FTP URL as given, so device-side credentials apply."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://10.1.100.220/IOS-XE/test.bin flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )
        self.assertEqual(self.device.native._secrets_filter.no_log, {"password": "pass"})

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_keeps_non_default_port(self, mock_verify):
        """A non-default port on the source URL survives into the copy command."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220:2121/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="ntc",
            token="ntc1234",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://ntc:ntc1234@10.1.100.220:2121/IOS-XE/test.bin flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_keeps_query_string(self, mock_verify):
        """A query string on the source URL survives into the copy command."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin?ver=2",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="ntc",
            token="ntc1234",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://ntc:ntc1234@10.1.100.220/IOS-XE/test.bin?ver=2 flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_encodes_argument_credentials(self, mock_verify):
        """Credentials passed as arguments are percent-encoded before they join the URL."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="us@er",
            token="p@ss/w0rd",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://us%40er:p%40ss%2Fw0rd@10.1.100.220/IOS-XE/test.bin flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_keeps_url_credentials_encoded_once(self, mock_verify):
        """Credentials read from the URL are already encoded and are not encoded again."""
        src = FileCopyModel(
            download_url="ftp://us%40er:p%40ss@10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://us%40er:p%40ss@10.1.100.220/IOS-XE/test.bin flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_hides_encoded_token(self, mock_verify):
        """The token is hidden in both its plain and its encoded form."""
        from pyntc.errors import FileTransferError

        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            username="ntc",
            token="p@ss/w0rd",
        )
        mock_verify.return_value = False
        no_log = self.device.native._secrets_filter.no_log
        registered = {}

        def capture_no_log(*args, **kwargs):
            registered.update(no_log)
            return "%Error opening ftp://ntc:p%40ss%2Fw0rd@10.1.100.220/IOS-XE/test.bin (Incorrect Login/Password)"

        self.device.native.find_prompt.return_value = "Router#"
        self.device.native.send_command.side_effect = capture_no_log
        pyntc_log = ios_module.log.get_log()

        with self.assertLogs(pyntc_log, level=logging.ERROR) as captured:
            with self.assertRaises(FileTransferError) as raised:
                self.device.remote_file_copy(src, file_system="flash:")

        logged = "\n".join(captured.output)
        self.assertIn("Incorrect Login/Password", logged)
        self.assertNotIn("p@ss/w0rd", logged)
        self.assertNotIn("p%40ss%2Fw0rd", logged)
        self.assertNotIn("p@ss/w0rd", str(raised.exception))
        self.assertNotIn("p%40ss%2Fw0rd", str(raised.exception))
        self.assertEqual(
            registered,
            {"password": "pass", "file_copy_token": "p@ss/w0rd", "file_copy_token_encoded": "p%40ss%2Fw0rd"},
        )
        self.assertEqual(no_log, {"password": "pass"})

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_scp_keeps_bare_url_and_walks_prompts(self, mock_verify):
        """IOS prompts for SCP credentials, so its URL stays free of them."""
        src = FileCopyModel(
            download_url="scp://10.1.100.220:2022/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="ntc",
            token="ntc1234",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.side_effect = [
            "Source username [ntc]?",
            "Password:",
            "94038 bytes copied in 3.017 secs",
        ]
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_has_calls(
            [
                mock.call(
                    "copy scp://10.1.100.220:2022/IOS-XE/test.bin flash:test.bin",
                    expect_string=mock.ANY,
                    read_timeout=900,
                ),
                mock.call("ntc", expect_string=mock.ANY, read_timeout=900, cmd_verify=True),
                mock.call("ntc1234", expect_string=mock.ANY, read_timeout=900, cmd_verify=False),
            ]
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_appends_vrf_for_ftp(self, mock_verify):
        """The copy command carries the VRF for schemes whose parser accepts it."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="ntc",
            token="ntc1234",
            vrf="Mgmt-vrf",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy ftp://ntc:ntc1234@10.1.100.220/IOS-XE/test.bin flash:test.bin vrf Mgmt-vrf",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_omits_vrf_for_http(self, mock_verify):
        """The HTTP copy command rejects a trailing vrf keyword, so it is never added."""
        src = FileCopyModel(
            download_url="http://10.1.100.220:8081/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            timeout=900,
            username="ntc",
            token="ntc1234",
            vrf="Mgmt-vrf",
        )
        mock_verify.side_effect = [False, True]
        self.device.native.send_command.return_value = "94038 bytes copied in 0.357 secs"
        self.device.native.find_prompt.return_value = "Router#"

        self.device.remote_file_copy(src, file_system="flash:")

        self.device.native.send_command.assert_called_once_with(
            "copy http://ntc:ntc1234@10.1.100.220:8081/IOS-XE/test.bin flash:test.bin",
            expect_string=mock.ANY,
            read_timeout=900,
        )

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_error_carries_device_output(self, mock_verify):
        """The raised error repeats what the device said, with the token removed."""
        from pyntc.errors import FileTransferError

        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            username="ntc",
            token="ntc1234",
        )
        mock_verify.return_value = False
        self.device.native.find_prompt.return_value = "Router#"
        self.device.native.send_command.return_value = (
            "%Error opening ftp://ntc:ntc1234@10.1.100.220/IOS-XE/test.bin (Incorrect Login/Password)"
        )

        with self.assertRaises(FileTransferError) as err:
            self.device.remote_file_copy(src, file_system="flash:")

        self.assertIn("Incorrect Login/Password", err.exception.message)
        self.assertNotIn("ntc1234", err.exception.message)

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_hides_url_token_from_logs(self, mock_verify):
        """The token in the copy URL is scrubbed from log records and unregistered afterwards."""
        from pyntc.errors import FileTransferError

        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            username="ntc",
            token="ntc1234",
        )
        mock_verify.return_value = False
        self.device.native.find_prompt.return_value = "Router#"
        self.device.native.send_command.return_value = (
            "%Error opening ftp://ntc:ntc1234@10.1.100.220/IOS-XE/test.bin (Incorrect Login/Password)"
        )
        pyntc_log = ios_module.log.get_log()

        with self.assertLogs(pyntc_log, level=logging.ERROR) as captured:
            with self.assertRaises(FileTransferError):
                self.device.remote_file_copy(src, file_system="flash:")

        logged = "\n".join(captured.output)
        self.assertIn("Incorrect Login/Password", logged)
        self.assertNotIn("ntc1234", logged)
        self.assertEqual(pyntc_log.filters, [])
        self.assertNotIn("file_copy_token", self.device.native._secrets_filter.no_log)

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_ftp_registers_token_with_netmiko(self, mock_verify):
        """The token joins netmiko's no_log mapping while the copy runs, and leaves afterwards."""
        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            username="ntc",
            token="ntc1234",
        )
        mock_verify.side_effect = [False, True]
        no_log = self.device.native._secrets_filter.no_log
        registered = {}

        def capture_no_log(*args, **kwargs):
            registered.update(no_log)
            return "94038 bytes copied in 0.357 secs"

        self.device.native.find_prompt.return_value = "Router#"
        self.device.native.send_command.side_effect = capture_no_log

        self.device.remote_file_copy(src, file_system="flash:")

        self.assertEqual(registered, {"password": "pass", "file_copy_token": "ntc1234"})
        self.assertEqual(no_log, {"password": "pass"})

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_scp_keeps_token_out_of_netmiko(self, mock_verify):
        """SCP answers a prompt for its password, so the token never joins the mapping."""
        src = FileCopyModel(
            download_url="scp://10.1.100.220:2022/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            username="ntc",
            token="ntc1234",
        )
        mock_verify.side_effect = [False, True]
        no_log = self.device.native._secrets_filter.no_log
        registered = {}
        responses = iter(["Source username [ntc]?", "Password:", "94038 bytes copied in 3.017 secs"])

        def capture_no_log(*args, **kwargs):
            registered.update(no_log)
            return next(responses)

        self.device.native.find_prompt.return_value = "Router#"
        self.device.native.send_command.side_effect = capture_no_log

        self.device.remote_file_copy(src, file_system="flash:")

        self.assertEqual(registered, {"password": "pass"})
        self.assertEqual(no_log, {"password": "pass"})

    @mock.patch.object(IOSDevice, "verify_file")
    def test_remote_file_copy_raises_on_unrecognized_output(self, mock_verify):
        """Output matching no prompt and no marker raises instead of looping forever."""
        from pyntc.errors import FileTransferError

        src = FileCopyModel(
            download_url="ftp://10.1.100.220/IOS-XE/test.bin",
            checksum="12345",
            file_name="test.bin",
            hashing_algorithm="md5",
            username="ntc",
            token="ntc1234",
        )
        mock_verify.return_value = False
        self.device.native.find_prompt.return_value = "Router#"
        self.device.native.send_command.return_value = "something the driver has never seen"

        with self.assertRaises(FileTransferError) as err:
            self.device.remote_file_copy(src, file_system="flash:")

        self.assertIn("Unexpected output", err.exception.message)


if __name__ == "__main__":
    unittest.main()


@mock.patch.object(IOSDevice, "open")
def test_port_none(patch):
    device = IOSDevice("host", "user", "pass", port=None)
    assert device.port == 22


def test_check_command_output_for_errors(ios_device):
    command_passes = ios_device._check_command_output_for_errors("valid command", "valid output")
    assert command_passes is None


@pytest.mark.parametrize("output", (r"% invalid output", "Error: invalid output"))
def test_check_command_output_for_errors_error(output, ios_device):
    with pytest.raises(ios_module.CommandError) as err:
        ios_device._check_command_output_for_errors("invalid command", output)
    assert err.value.command == "invalid command"
    assert err.value.cli_error_msg == output


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_pass_string(mock_enter_config, mock_check_for_errors, ios_config):
    command = "no service pad"
    device = ios_config(["no_service_pad.txt"])
    result = device.config(command)

    assert isinstance(result, str)  # TODO: Change to list when deprecating config_list
    mock_enter_config.assert_called_once()
    mock_check_for_errors.assert_called_with(command, result)
    mock_check_for_errors.assert_called_once()
    device.native.send_config_set.assert_called_with(command, enter_config_mode=False, exit_config_mode=False)
    device.native.send_config_set.assert_called_once()
    device.native.exit_config_mode.assert_called_once()


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_pass_list(mock_enter_config, mock_check_for_errors, ios_config):
    command = ["interface Gig0", "description x-connect"]
    device = ios_config([f"{cmd}.txt" for cmd in command])
    result = device.config(command)

    assert isinstance(result, list)
    assert len(result) == 2
    mock_enter_config.assert_called_once()
    mock_check_for_errors.assert_has_calls(mock.call(command[index], result[index]) for index in range(2))
    device.native.send_config_set.assert_has_calls(
        mock.call(cmd, enter_config_mode=False, exit_config_mode=False) for cmd in command
    )
    device.native.exit_config_mode.assert_called_once()


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_pass_netmiko_args(mock_enter_config, mock_check_for_errors, ios_config):
    command = ["a"]
    device = ios_config([1])
    netmiko_args = {"strip_prompt": True}
    device.config(command, **netmiko_args)

    device.native.send_config_set.assert_called_with(
        command[0], enter_config_mode=False, exit_config_mode=False, strip_prompt=True
    )


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_pass_invalid_netmiko_args(mock_enter_config, mock_check_for_errors, ios_config):
    error_message = "send_config_set() got an unexpected keyword argument 'invalid_arg'"
    device = ios_config([TypeError(error_message)])
    netmiko_args = {"invalid_arg": True}
    with pytest.raises(TypeError) as error:
        device.config("command", **netmiko_args)

    assert error.value.args[0] == (f"Netmiko Driver's {error_message}")
    mock_check_for_errors.assert_not_called()
    device.native.exit_config_mode.assert_called_once()


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_disable_enter_config(mock_enter_config, mock_check_for_errors, ios_config):
    command = ["a"]
    config_effects = [1]
    device = ios_config(config_effects)
    device.config(command, enter_config_mode=False)

    device.native.send_config_set.assert_called_with(command[0], enter_config_mode=False, exit_config_mode=False)
    mock_enter_config.assert_not_called()
    device.native.exit_config_mode.assert_called_once()


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_disable_exit_config(mock_enter_config, mock_check_for_errors, ios_config):
    command = ["a"]
    config_effects = [1]
    device = ios_config(config_effects)
    device.config(command, exit_config_mode=False)

    device.native.send_config_set.assert_called_with(command[0], enter_config_mode=False, exit_config_mode=False)
    mock_enter_config.assert_called_once()
    device.native.exit_config_mode.assert_not_called()


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_pass_invalid_string_command(mock_enter_config, mock_check_for_errors, ios_config):
    command = "invalid command"
    result = r"% invalid output"
    mock_check_for_errors.side_effect = [ios_module.CommandError(command, result)]
    device = ios_config(result)
    with pytest.raises(ios_module.CommandError) as err:
        device.config(command)

    device.native.send_config_set.assert_called_with(command, enter_config_mode=False, exit_config_mode=False)
    mock_check_for_errors.assert_called_once()
    device.native.exit_config_mode.assert_called_once()
    assert err.value.command == command
    assert err.value.cli_error_msg == result


@mock.patch.object(IOSDevice, "_check_command_output_for_errors")
@mock.patch.object(IOSDevice, "_enter_config")
def test_config_pass_invalid_list_command(mock_enter_config, mock_check_for_errors, ios_config):
    mock_check_for_errors.side_effect = [
        "valid output",
        ios_module.CommandError("invalid command", r"% invalid output"),
    ]
    command = ["valid command", "invalid command", "another valid command"]
    result = ["valid output", r"% invalid output"]
    device = ios_config(result)
    with pytest.raises(ios_module.CommandListError) as err:
        device.config(command)

    device.native.send_config_set.assert_has_calls(
        (
            mock.call(command[0], enter_config_mode=False, exit_config_mode=False),
            mock.call(command[1], enter_config_mode=False, exit_config_mode=False),
        )
    )
    assert (
        mock.call(command[2], enter_config_mode=False, exit_config_mode=False)
        not in device.native.send_config_set.call_args_list
    )
    mock_check_for_errors.assert_called_with(command[1], result[1])
    device.native.exit_config_mode.assert_called_once()
    assert err.value.commands == command[:2]
    assert err.value.command == command[1]


@mock.patch.object(IOSDevice, "config")
def test_config_list(mock_config, ios_device):
    config_commands = ["a", "b"]
    ios_device.config(config_commands)
    mock_config.assert_called_with(config_commands)


@mock.patch.object(IOSDevice, "config")
def test_config_list_pass_netmiko_args(mock_config, ios_device):
    config_commands = ["a", "b"]
    ios_device.config(config_commands, strip_prompt=True)
    mock_config.assert_called_with(config_commands, strip_prompt=True)


@mock.patch.object(IOSDevice, "running_config", new_callable=mock.PropertyMock)
def test_backup_running_config(mock_running_config, ios_device):
    mock_running_config_return_value = "This\nis\na\nmock\nconfig\n"
    mock_running_config.return_value = mock_running_config_return_value
    filename = "local_running_config"
    ios_device.backup_running_config(filename)
    with open(filename, "r") as f:
        contents = f.read()
    os.remove(filename)
    assert contents == mock_running_config_return_value
    mock_running_config.assert_called()


@mock.patch.object(IOSDevice, "is_active")
@mock.patch.object(IOSDevice, "redundancy_state", new_callable=mock.PropertyMock)
def test_confirm_is_active(mock_redundancy_state, mock_is_active, ios_device):
    mock_is_active.return_value = True
    actual = ios_device.confirm_is_active()
    assert actual is True
    mock_redundancy_state.assert_not_called()


@mock.patch.object(IOSDevice, "is_active")
@mock.patch.object(IOSDevice, "peer_redundancy_state", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "redundancy_state", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "close")
@mock.patch.object(IOSDevice, "open")
@mock.patch("pyntc.devices.ios_device.ConnectHandler")
def test_confirm_is_active_not_active(
    mock_connect_handler, mock_open, mock_close, mock_redundancy_state, mock_peer_redundancy_state, mock_is_active
):
    mock_is_active.return_value = False
    mock_redundancy_state.return_value = "standby hot"
    device = IOSDevice("host", "user", "password")
    with pytest.raises(ios_module.DeviceNotActiveError):
        device.confirm_is_active()

    mock_redundancy_state.assert_called_once()
    mock_peer_redundancy_state.assert_called_once()
    mock_close.assert_called_once()


@pytest.mark.parametrize("expected", ((True,), (False,)))
def test_connected_getter(expected, ios_device):
    ios_device._connected = expected
    assert ios_device.connected is expected


@pytest.mark.parametrize("expected", ((True,), (False,)))
def test_connected_setter(expected, ios_device):
    ios_device._connected = not expected
    assert ios_device._connected is not expected
    ios_device.connected = expected
    assert ios_device._connected is expected


@mock.patch.object(IOSDevice, "redundancy_state", new_callable=mock.PropertyMock)
@pytest.mark.parametrize(
    "redundancy_state,expected",
    (("active", True), ("standby hot", False), (None, True)),
    ids=("active", "standby_hot", "unsupported"),
)
def test_is_active(mock_redundancy_state, ios_device, redundancy_state, expected):
    mock_redundancy_state.return_value = redundancy_state
    actual = ios_device.is_active()
    assert actual is expected


@mock.patch("pyntc.devices.ios_device.ConnectHandler")
@mock.patch.object(IOSDevice, "connected", new_callable=mock.PropertyMock)
def test_open_prompt_found(mock_connected, mock_connect_handler, ios_device):
    mock_connected.return_value = True
    ios_device.open()
    assert ios_device._connected is True
    ios_device.native.find_prompt.assert_called()
    mock_connected.assert_has_calls((mock.call(), mock.call()))
    mock_connect_handler.assert_not_called()


@mock.patch("pyntc.devices.ios_device.ConnectHandler")
@mock.patch.object(IOSDevice, "connected", new_callable=mock.PropertyMock)
def test_open_prompt_not_found(mock_connected, mock_connect_handler, ios_device):
    mock_connected.side_effect = [True, False]
    ios_device.native.find_prompt.side_effect = [Exception]
    ios_device.open()
    assert ios_device._connected is True
    mock_connected.assert_has_calls((mock.call(), mock.call()))
    mock_connect_handler.assert_called()


@mock.patch("pyntc.devices.ios_device.ConnectHandler")
@mock.patch.object(IOSDevice, "connected", new_callable=mock.PropertyMock)
def test_open_not_connected(mock_connected, mock_connect_handler, ios_device):
    mock_connected.return_value = False
    ios_device._connected = False
    ios_device.open()
    assert ios_device._connected is True
    ios_device.native.find_prompt.assert_not_called()
    mock_connected.assert_has_calls((mock.call(), mock.call()))
    mock_connect_handler.assert_called()


@mock.patch("pyntc.devices.ios_device.ConnectHandler")
@mock.patch.object(IOSDevice, "connected", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "confirm_is_active")
def test_open_standby(mock_confirm, mock_connected, mock_connect_handler, ios_device):
    mock_connected.side_effect = [False, False, True]
    mock_confirm.side_effect = [ios_module.DeviceNotActiveError("host1", "standby", "active")]
    with pytest.raises(ios_module.DeviceNotActiveError):
        ios_device.open()

    ios_device.native.find_prompt.assert_not_called()
    mock_connected.assert_has_calls((mock.call(),) * 2)


@pytest.mark.parametrize(
    "filename,expected",
    (("show_redundancy", "standby hot"), ("show_redundancy_no_peer", "disabled")),
    ids=("standby_hot", "disabled"),
)
def test_peer_redundancy_state(filename, expected, ios_show):
    device = ios_show([f"{filename}.txt"])
    actual = device.peer_redundancy_state
    assert actual == expected


def test_peer_redundancy_state_unsupported(ios_show):
    device = ios_show([ios_module.CommandError("show redundancy", "unsupported")])
    actual = device.peer_redundancy_state
    assert actual is None


def test_re_show_redundancy(ios_show, ios_redundancy_info, ios_redundancy_self, ios_redundancy_other):
    device = ios_show(["show_redundancy.txt"])
    show_redundancy = device.show("show redundancy")
    re_show_redundancy = ios_module.RE_SHOW_REDUNDANCY.match(show_redundancy)
    assert re_show_redundancy.groupdict() == {
        "info": ios_redundancy_info,
        "self": ios_redundancy_self,
        "other": ios_redundancy_other,
    }


def test_re_show_redundancy_no_peer(ios_show, ios_redundancy_info, ios_redundancy_self):
    device = ios_show(["show_redundancy_no_peer.txt"])
    show_redundancy = device.show("show redundancy")
    re_show_redundancy = ios_module.RE_SHOW_REDUNDANCY.match(show_redundancy)
    assert re_show_redundancy.groupdict() == {"info": ios_redundancy_info, "self": ios_redundancy_self, "other": None}


def test_re_show_redundancy_no_peer_slot_unavailable(ios_show, ios_redundancy_info, ios_redundancy_self):
    device = ios_show(["show_redundancy_slot_unavailable.txt"])
    show_redundancy = device.show("show_redundancy")
    re_show_redundancy = ios_module.RE_SHOW_REDUNDANCY.match(show_redundancy)
    assert re_show_redundancy.groupdict() == {"info": ios_redundancy_info, "self": ios_redundancy_self, "other": None}


def test_re_redundancy_operation_mode(ios_redundancy_info):
    re_operational_mode = ios_module.RE_REDUNDANCY_OPERATION_MODE.search(ios_redundancy_info)
    assert re_operational_mode.group(1) == "Stateful Switchover"


@pytest.mark.parametrize(
    "output,expected",
    (
        ("a\n  Current Software state = ACTIVE \n  b", "ACTIVE"),
        ("a\n  Current Software state = STANDBY HOT \n  b", "STANDBY HOT"),
    ),
    ids=("active", "standby_hot"),
)
def test_re_redundancy_state(output, expected):
    re_redundancy_state = ios_module.RE_REDUNDANCY_STATE.search(output)
    actual = re_redundancy_state.group(1)
    assert actual == expected


def test_redundancy_mode(ios_show):
    device = ios_show(["show_redundancy.txt"])
    actual = device.redundancy_mode
    assert actual == "stateful switchover"


def test_redundancy_mode_unsupported_command(ios_show):
    device = ios_show([ios_module.CommandError("show redundancy", "unsupported")])
    actual = device.redundancy_mode
    assert actual == "n/a"


@pytest.mark.parametrize(
    "filename,expected",
    (("show_redundancy", "active"), ("show_redundancy_standby", "standby hot")),
    ids=("active", "standby_hot"),
)
def test_redundancy_state(filename, expected, ios_show):
    device = ios_show([f"{filename}.txt"])
    actual = device.redundancy_state
    assert actual == expected


def test_redundancy_state_unsupported(ios_show):
    device = ios_show([ios_module.CommandError("show redundancy", "unsupported")])
    actual = device.redundancy_state
    assert actual is None


def test_get_file_system(ios_show):
    filename = "dir"
    expected = "flash:"
    device = ios_show([f"{filename}.txt"])
    actual = device._get_file_system()
    assert actual == expected


def test_get_file_system_first_error_then_pass(ios_show):
    filename = "dir"
    expected = "flash:"
    device = ios_show(["", f"{filename}.txt"])
    actual = device._get_file_system()
    assert actual == expected

    device.show.assert_has_calls([mock.call("dir")] * 2)


@mock.patch.object(IOSDevice, "hostname", new_callable=mock.PropertyMock)
def test_get_file_system_raise_error(mock_hostname, ios_show):
    # Set the command to run 5 times
    device = ios_show([""] * 5)

    # Set a return value for the Facts mock
    mock_hostname.return_value = "pyntc-rtr"

    # Test with the raises
    with pytest.raises(ios_module.FileSystemNotFoundError):
        device._get_file_system()

    # Assert of the calls
    device.show.assert_has_calls([mock.call("dir")] * 5)


def test_send_command_error(ios_native_send_command):
    command = "send_command_error"
    device = ios_native_send_command([f"{command}.txt"])
    with pytest.raises(ios_module.CommandError):
        device._send_command(command)
    device.native.send_command.assert_called()


def test_send_command_expect(ios_native_send_command):
    command = "send_command_expect"
    device = ios_native_send_command([f"{command}.txt"])
    device._send_command(command, expect_string="Continue?")
    device.native.send_command.assert_called_with(command_string="send_command_expect", expect_string="Continue?")


def test_send_command_timing(ios_native_send_command_timing):
    command = "send_command_timing"
    device = ios_native_send_command_timing([f"{command}.txt"])
    device.native.send_command_timing(command)
    device.native.send_command_timing.assert_called()
    device.native.send_command_timing.assert_called_with(command)


@mock.patch.object(IOSDevice, "_get_file_system", return_value="flash:")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_pass_standard(mock_save, mock_boot_options, mock_config, mock_file_system, ios_show):
    device = ios_show(["dir_flash:.txt", "boot system flash:c3560-advipservicesk9-mz.122-44.SE.bin"])
    mock_boot_options.return_value = {"sys": BOOT_IMAGE}
    device.set_boot_options(BOOT_IMAGE)
    mock_config.assert_called_with(["no boot system", f"boot system flash:{BOOT_IMAGE}"])
    mock_file_system.assert_called_once()
    mock_config.assert_called_once()
    mock_save.assert_called_once()
    mock_boot_options.assert_called_once()


@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_pass_backslash(mock_save, mock_boot_options, mock_config, mock_file_system, ios_show):
    device = ios_show(["dir_flash:.txt", "boot system flash:/c3560-advipservicesk9-mz.122-44.SE.bin"])
    mock_boot_options.return_value = {"sys": BOOT_IMAGE}
    device.set_boot_options(BOOT_IMAGE, file_system="flash:")
    mock_config.assert_called_with(["no boot system", f"boot system flash:/{BOOT_IMAGE}"])
    mock_file_system.assert_not_called()
    mock_config.assert_called_once()
    mock_save.assert_called_once()
    mock_boot_options.assert_called_once()


@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_pass_double_flash(mock_save, mock_boot_options, mock_config, mock_file_system, ios_show):
    device = ios_show(["dir_flash:.txt", "boot system flash flash:c3560-advipservicesk9-mz.122-44.SE.bin"])
    mock_boot_options.return_value = {"sys": BOOT_IMAGE}
    device.set_boot_options(BOOT_IMAGE, file_system="flash:")
    mock_config.assert_called_with(["no boot system", f"boot system flash flash:{BOOT_IMAGE}"])
    mock_file_system.assert_not_called()
    mock_config.assert_called_once()
    mock_save.assert_called_once()
    mock_boot_options.assert_called_once()


@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_pass_with_space(mock_save, mock_boot_options, mock_config, mock_file_system, ios_show):
    device = ios_show(["dir_flash:.txt", "boot system flash c3560-advipservicesk9-mz.122-44.SE.bin"])
    mock_boot_options.return_value = {"sys": BOOT_IMAGE}
    device.set_boot_options(BOOT_IMAGE, file_system="flash:")
    mock_config.assert_called_with(["no boot system", f"boot system flash {BOOT_IMAGE}"])
    mock_file_system.assert_not_called()
    mock_config.assert_called_once()
    mock_save.assert_called_once()
    mock_boot_options.assert_called_once()


@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_pass_with_switch_all(mock_save, mock_boot_options, mock_config, mock_file_system, ios_show):
    device = ios_show(["dir_flash:.txt", "boot system switch all flash:c3560-advipservicesk9-mz.122-44.SE.bin"])
    mock_boot_options.return_value = {"sys": BOOT_IMAGE}
    device.set_boot_options(BOOT_IMAGE, file_system="flash:")
    mock_config.assert_called_with(["no boot system", f"boot system switch all flash:{BOOT_IMAGE}"])
    mock_file_system.assert_not_called()
    mock_config.assert_called_once()
    mock_save.assert_called_once()
    mock_boot_options.assert_called_once()


@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=lambda: {"sys": None})
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_raise_commanderror(mock_save, mock_boot_options, mock_config, mock_file_system, ios_show):
    device = ios_show(["dir_flash:.txt", "boot flash:c3560-advipservicesk9-mz.122-44.SE.bin"])
    with pytest.raises(ios_module.CommandError) as err:
        device.set_boot_options(BOOT_IMAGE, file_system="flash:")

    assert (
        err.value.message
        == "Command boot system flash was not successful: Unable to determine the boot system configuration syntax. Current config is {0}".format(
            "boot flash:c3560-advipservicesk9-mz.122-44.SE.bin"
        )
    )
    mock_config.assert_not_called()


# @mock.patch.object(IOSDevice, "config")
# @mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
# @mock.patch.object(IOSDevice, "save")
# def test_set_boot_options_with_spaces(mock_save, mock_boot_options, mock_config, ios_show):
#     device = ios_show(["dir_flash:.txt", ""])
#     mock_config.side_effect = [
#         ios_module.CommandListError(
#             ["no boot system", "invalid boot command"],
#             "invalid boot command",
#             r"% Invalid command",
#         ),
#         "valid boot command",
#     ]
#     mock_boot_options.return_value = {"sys": BOOT_IMAGE}
#     device.set_boot_options(BOOT_IMAGE, file_system="flash:")
#     mock_config.assert_has_calls(
#         [
#             mock.call(["no boot system", f"boot system flash:/{BOOT_IMAGE}"]),
#             mock.call(["no boot system", f"boot system flash {BOOT_IMAGE}"]),
#         ]
#     )
#     mock_save.assert_called_once()


@mock.patch.object(IOSDevice, "hostname", new_callable=mock.PropertyMock)
def test_set_boot_options_no_file(mock_hostname, ios_show):
    bad_image = "bad_image.bin"
    host = "ios_host"
    file_system = "flash:"
    mock_hostname.return_value = host
    device = ios_show(["dir_flash:.txt"])
    with pytest.raises(ios_module.NTCFileNotFoundError) as err:
        device.set_boot_options(bad_image, file_system=file_system)

    assert err.value.message == f"{bad_image} was not found in {file_system} on {host}"


@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_bad_boot(mock_save, mock_config, mock_boot_options, ios_show):
    bad_image = "bad_image.bin"
    mock_boot_options.return_value = {"sys": bad_image}
    device = ios_show(["dir_flash:.txt", "boot system flash:c3560-advipservicesk9-mz.122-44.SE.bin"])
    with pytest.raises(ios_module.CommandError) as err:
        device.set_boot_options(BOOT_IMAGE, file_system="flash:")

    assert err.value.command == f"boot system flash:{BOOT_IMAGE}"
    assert err.value.cli_error_msg == f"Setting boot command did not yield expected results, found {bad_image}"


@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "config")
@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "save")
def test_set_boot_options_image_packages_conf_file(
    mock_save, mock_boot_options, mock_config, mock_file_system, ios_show
):
    device = ios_show(["dir_flash:.txt"])
    mock_boot_options.return_value = {"sys": ios_module.INSTALL_MODE_FILE_NAME}
    device.set_boot_options(ios_module.INSTALL_MODE_FILE_NAME, file_system="flash:/")
    mock_config.assert_called_with(["no boot system", f"boot system flash:/{ios_module.INSTALL_MODE_FILE_NAME}"])
    mock_file_system.assert_not_called()
    mock_config.assert_called_once()
    mock_save.assert_called_once()
    mock_boot_options.assert_called_once()


#
# TESTS FOR IOS INSTALL MODE PROPERTY
#


@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
def test_install_mode_true_when_boot_image_is_packages_conf(mock_boot_options, ios_device):
    mock_boot_options.return_value = {"sys": ios_module.INSTALL_MODE_FILE_NAME}
    assert ios_device.install_mode is True


@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
def test_install_mode_false_for_image_bin(mock_boot_options, ios_device):
    mock_boot_options.return_value = {"sys": "cat9k_iosxe.16.12.04.SPA.bin"}
    assert ios_device.install_mode is False


@mock.patch.object(IOSDevice, "boot_options", new_callable=mock.PropertyMock)
def test_install_mode_false_for_missing_sys_key(mock_boot_options, ios_device):
    mock_boot_options.return_value = {}
    assert ios_device.install_mode is False


#
# TESTS FOR IOS INSTALL MODE METHOD
#


# Test install mode upgrade for install mode with latest method
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_image_booted.side_effect = [False, True]
    mock_show.side_effect = [IOError("Search pattern never detected in send_command")]
    # Call the install os function
    actual = ios_device.install_os(image_name)

    # Check the results
    mock_set_boot_options.assert_called_with("packages.conf")
    mock_show.assert_called_with(
        f"install add file {file_system}{image_name} activate commit prompt-level none", read_timeout=2000
    )
    mock_reboot.assert_not_called()
    mock_os_version.assert_called()
    mock_image_booted.assert_called()
    mock_wait_for_reboot.assert_called()
    assert actual is True


# Test install mode upgrade fail
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
@mock.patch.object(IOSDevice, "hostname", new_callable=mock.PropertyMock)
def test_install_os_install_mode_failed(
    mock_hostname,
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    mock_install_mode.return_value = True
    mock_hostname.return_value = "ntc-rtr01"
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_image_booted.side_effect = [False, False]
    mock_show.side_effect = [IOError("Search pattern never detected in send_command")]
    # Call the install os function
    with pytest.raises(ios_module.OSInstallError) as err:
        ios_device.install_os(image_name)

    assert err.value.message == "ntc-rtr01 was unable to boot into packages.conf"

    # Check the results
    mock_set_boot_options.assert_called_with("packages.conf")
    mock_show.assert_called_with(
        f"install add file {file_system}{image_name} activate commit prompt-level none", read_timeout=2000
    )
    mock_reboot.assert_not_called()
    mock_os_version.assert_called()
    mock_image_booted.assert_called()
    mock_wait_for_reboot.assert_called()


# Test install mode upgrade raises when the device reports a failure after other output
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock, return_value=True)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock, return_value="17.09.04a")
@mock.patch.object(IOSDevice, "hostname", new_callable=mock.PropertyMock, return_value="ntc-rtr01")
@mock.patch.object(IOSDevice, "_image_booted", return_value=False)
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system", return_value="flash:")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode_failed_after_other_output(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_hostname,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.17.06.04.SPA.bin"
    failure = f"FAILED: add_activate_commit /mnt/sd3/user/{image_name} Wed Mar 19 19:41:29 UTC 2025"
    mock_show.return_value = (
        "install_add_activate_commit: START Wed Mar 19 19:41:29 UTC 2025\n"
        "install_add: Adding IMG\n"
        " [2] Switch 2 Warning!!! Image is being downgraded from 17.09.04a.0.6 to 17.06.04.0.4912.\n"
        f"{failure}"
    )

    with pytest.raises(ios_module.OSInstallError) as err:
        ios_device.install_os(image_name)

    assert failure in err.value.message
    mock_wait_for_reboot.assert_not_called()
    mock_reboot.assert_not_called()


# Test install mode upgrade does not mistake a successful install for a failure
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock, return_value=True)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock, return_value="17.06.04")
@mock.patch.object(IOSDevice, "_image_booted", side_effect=[False, True])
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system", return_value="flash:")
def test_install_os_install_mode_success_output(
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.17.09.04a.SPA.bin"
    mock_show.return_value = (
        "install_add_activate_commit: START Wed Mar 19 19:41:29 UTC 2025\n"
        "install_add: Adding IMG\n"
        f"SUCCESS: install_add_activate_commit /flash/{image_name} Wed Mar 19 19:55:02 UTC 2025"
    )

    assert ios_device.install_os(image_name) is True
    mock_wait_for_reboot.assert_called_once()


# Test install mode upgrade falls back to the legacy command and completes successfully
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode_fallback_success(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_image_booted.side_effect = [False, True]
    mock_show.side_effect = [
        ios_module.CommandError("install add command", "% failure"),
        "install successful",
    ]
    # Call the install_os
    actual = ios_device.install_os(image_name)

    # Test the results
    mock_show.assert_called_with(
        f"request platform software package install switch all file {file_system}{image_name} auto-copy",
        read_timeout=2000,
    )
    mock_reboot.assert_called()
    assert actual is True


# Test install mode upgrade legacy fallback failure preserves the original install error
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode_fallback_failure_preserves_original_error(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_image_booted.side_effect = [False]
    original_error = ios_module.CommandError(
        "install add command", "FAILED: Expanding all-in-one software package failed in switch 3"
    )
    mock_show.side_effect = [
        original_error,
        ios_module.CommandError("request platform command", "% Invalid input detected at '^' marker."),
    ]
    # Call the install_os
    with pytest.raises(ios_module.CommandError) as err:
        ios_device.install_os(image_name)

    # Both the fallback error and the original install error are in the message
    assert "% Invalid input detected" in err.value.message
    assert "FAILED: Expanding all-in-one software package failed in switch 3" in err.value.message
    assert err.value.__cause__ is original_error
    mock_reboot.assert_not_called()


# Test install mode upgrade for install mode with latest method
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode_no_upgrade(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_image_booted.side_effect = [True, True]
    mock_show.side_effect = [IOError("Search pattern never detected in send_command")]
    # Call the install os function
    actual = ios_device.install_os(image_name)

    # Check the results
    mock_set_boot_options.assert_not_called()
    mock_show.assert_not_called()
    mock_reboot.assert_not_called()
    mock_os_version.assert_not_called()
    mock_image_booted.assert_called_once()
    mock_wait_for_reboot.assert_not_called()
    assert actual is False


#
# FROM CISCO IOS EVEREST VERSION TESTS
#


# Test install mode upgrade for install mode with interim method on OS Version
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode_from_everest(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.6.1"
    mock_image_booted.side_effect = [False, True]
    # Call the install_os
    actual = ios_device.install_os(image_name)

    # Test the results
    mock_set_boot_options.assert_called_with("packages.conf")
    mock_show.assert_called_with(
        f"request platform software package install switch all file {file_system}{image_name} auto-copy",
        read_timeout=2000,
    )
    mock_reboot.assert_called()
    mock_os_version.assert_called()
    mock_image_booted.assert_called()
    mock_wait_for_reboot.assert_called()
    assert actual is True


# Test install mode upgrade for install mode with interim method on OS Version with error unable to complete
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
# Mock hostname for error handling
@mock.patch.object(IOSDevice, "hostname", new_callable=mock.PropertyMock)
def test_install_os_install_mode_from_everest_failed(
    mock_hostname,
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    mock_install_mode.return_value = True
    mock_hostname.return_value = "ntc-rtr01"
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.6.1"
    mock_image_booted.side_effect = [False, False]
    # Call the install_os
    with pytest.raises(ios_module.OSInstallError) as err:
        ios_device.install_os(image_name)

    assert err.value.message == "ntc-rtr01 was unable to boot into packages.conf"

    # Test the results
    mock_set_boot_options.assert_called_with("packages.conf")
    mock_show.assert_called_with(
        f"request platform software package install switch all file {file_system}{image_name} auto-copy",
        read_timeout=2000,
    )
    mock_reboot.assert_called()
    mock_os_version.assert_called()
    mock_image_booted.assert_called()
    mock_wait_for_reboot.assert_called()


# Test install mode upgrade for install mode with interim method on OS Version with error unable to complete
@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
# Mock hostname for error handling
@mock.patch.object(IOSDevice, "hostname", new_callable=mock.PropertyMock)
def test_install_os_install_mode_from_everest_to_everest(
    mock_hostname,
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    mock_install_mode.return_value = True
    mock_hostname.return_value = "ntc-rtr01"
    image_name = "cat9k_iosxe.16.05.01a.SPA.bin"
    file_system = "flash:"
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.5.1"
    mock_image_booted.side_effect = [True, True]
    # Call the install_os
    actual = ios_device.install_os(image_name)

    # Test the results
    mock_set_boot_options.assert_not_called()
    mock_show.assert_not_called()
    mock_reboot.assert_not_called()
    mock_os_version.assert_not_called()
    mock_image_booted.assert_called_once()
    mock_wait_for_reboot.assert_not_called()
    assert actual is False


@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_has_reload_happened_recently")
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
@mock.patch.object(time, "sleep")
def test_install_os_install_mode_with_retries(
    mock_sleep,
    mock_reboot,
    mock_get_file_system,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_has_reload_happened_recently,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_has_reload_happened_recently.side_effect = [False, False, True]
    mock_image_booted.side_effect = [False, True]
    mock_sleep.return_value = None
    mock_show.return_value = "show must go on"
    # Call the install os function
    actual = ios_device.install_os(image_name)

    # Check the results
    mock_set_boot_options.assert_called_with("packages.conf")
    mock_show.assert_any_call(
        f"install add file {file_system}{image_name} activate commit prompt-level none", read_timeout=2000
    )
    mock_show.assert_any_call("show version")
    mock_reboot.assert_not_called()
    mock_os_version.assert_called()
    mock_image_booted.assert_called()
    assert actual is True


#
# TESTS FOR install_os PROPERTY-DRIVEN BEHAVIOR & DEPRECATION
#


@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_uses_install_mode_property_true(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    mock_install_mode.return_value = True
    mock_get_file_system.return_value = file_system
    mock_image_booted.side_effect = [False, True]
    mock_show.side_effect = [IOError("Search pattern never detected in send_command")]
    with mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock) as mock_os_version:
        mock_os_version.return_value = "16.12.03a"
        actual = ios_device.install_os(image_name)

    mock_set_boot_options.assert_called_with("packages.conf")
    mock_show.assert_called_with(
        f"install add file {file_system}{image_name} activate commit prompt-level none", read_timeout=2000
    )
    mock_reboot.assert_not_called()
    mock_wait_for_reboot.assert_called()
    assert actual is True


@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_uses_install_mode_property_false(
    mock_reboot,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    mock_install_mode.return_value = False
    mock_image_booted.side_effect = [False, True]
    actual = ios_device.install_os(image_name)

    mock_set_boot_options.assert_called_once_with(image_name)
    # The install-mode "install add file" command must NOT be issued on the legacy path.
    for call in mock_show.call_args_list:
        args, _ = call
        if args:
            assert "install add file" not in args[0]
    mock_reboot.assert_called_once()
    mock_wait_for_reboot.assert_called()
    assert actual is True


@mock.patch.object(IOSDevice, "install_mode", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "os_version", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_image_booted")
@mock.patch.object(IOSDevice, "set_boot_options")
@mock.patch.object(IOSDevice, "show")
@mock.patch.object(IOSDevice, "_wait_for_device_reboot")
@mock.patch.object(IOSDevice, "_get_file_system")
@mock.patch.object(IOSDevice, "reboot")
def test_install_os_install_mode_kwarg_emits_deprecation_warning(
    mock_reboot,
    mock_get_file_system,
    mock_wait_for_reboot,
    mock_show,
    mock_set_boot_options,
    mock_image_booted,
    mock_os_version,
    mock_install_mode,
    ios_device,
):
    image_name = "cat9k_iosxe.16.12.04.SPA.bin"
    file_system = "flash:"
    # Property would say False, but the explicit kwarg must override.
    mock_install_mode.return_value = False
    mock_get_file_system.return_value = file_system
    mock_os_version.return_value = "16.12.03a"
    mock_image_booted.side_effect = [False, True]
    mock_show.side_effect = [IOError("Search pattern never detected in send_command")]

    with pytest.warns(DeprecationWarning, match="install_mode argument"):
        actual = ios_device.install_os(image_name, install_mode=True)

    mock_set_boot_options.assert_called_with("packages.conf")
    assert actual is True


def test_show(ios_send_command):
    command = "show_ip_arp"
    device = ios_send_command([f"{command}.txt"])
    device.show(command)
    device._send_command.assert_called_with("show_ip_arp", expect_string=None)
    device._send_command.assert_called_once()


def test_show_expect(ios_send_command):
    command = "show_ip_arp"
    expect = "this string"
    device = ios_send_command([f"{command}.txt"])
    device.show(command, expect)
    device._send_command.assert_called_with("show_ip_arp", expect_string=expect)


def test_show_expect_netmiko_args(ios_send_command):
    command = "show_ip_arp"
    expect = "this string"
    netmiko_args = {"some_flag": "passed"}
    device = ios_send_command([f"{command}.txt"])
    device.show(command, expect, **netmiko_args)
    device._send_command.assert_called_with("show_ip_arp", expect_string=expect, **netmiko_args)


def test_show_netmiko_args(ios_send_command):
    command = "show_ip_arp"
    netmiko_args = {"some_flag": "passed"}
    device = ios_send_command([f"{command}.txt"])
    device.show(command, **netmiko_args)
    device._send_command.assert_called_with("show_ip_arp", expect_string=None, **netmiko_args)


def test_show_list(ios_native_send_command):
    commands = ["show_version", "show_ip_arp"]
    device = ios_native_send_command([f"{commands[0]}.txt", f"{commands[1]}"])
    device.show(commands)
    device.native.send_command.assert_has_calls(
        [mock.call(command_string="show_version"), mock.call(command_string="show_ip_arp")]
    )


@mock.patch.object(IOSDevice, "model", new_callable=mock.PropertyMock)
@mock.patch.object(IOSDevice, "_show_vlan")
def test_vlans(mock_show_vlan, mock_model, ios_show):
    mock_model.return_value = "WS-3750"
    device = ios_show(["show_vlan.txt"])
    mock_show_vlan.return_value = [{"vlan_id": "1"}, {"vlan_id": "2"}, {"vlan_id": "3"}, {"vlan_id": "4"}]
    assert device.vlans == ["1", "2", "3", "4"]


@pytest.mark.parametrize("show_boot_out", (SHOW_BOOT_VARIABLE, SHOW_BOOT_PATH_LIST), ids=("bootvar", "bootpath"))
@mock.patch.object(IOSDevice, "_get_file_system", return_value="flash:")
def test_boot_options_show_boot(mock_boot, show_boot_out, ios_native_send_command):
    results = [ios_module.CommandError("show bootvar", "fail"), show_boot_out]
    device = ios_native_send_command(results)
    boot_options = device.boot_options
    assert boot_options == {"sys": BOOT_IMAGE}
    device.native.send_command.assert_called_with(command_string="show boot")


def test_image_booted_bundle_version(ios_show):
    device = ios_show(["show_version.txt"])
    assert device._image_booted(image_name="c3750-ipservicesk9-mz.150-2.SE11.bin")


def test_image_booted_bundle_version_false(ios_show):
    device = ios_show(["show_version.txt"])
    assert not device._image_booted(image_name="c3750-ipservicesk9-mz.150-2.SE12.bin")


def test_image_booted_install_mode(ios_show):
    device = ios_show(["show_version_install_mode.txt"])
    assert device._image_booted(image_name="c3750-ipservicesk9-mz.16.09.03.SPA.bin")


def test_image_booted_install_mode_fail(ios_show):
    device = ios_show(["show_version_install_mode.txt"])
    assert not device._image_booted(image_name="c3750-ipservicesk9-mz.16.09.04.SPA.bin")
