import unittest
import sys
import os
import base64
from unittest import mock
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from src.siseli_bridge.parsers import decode_remaining_length, extract_mqtt_packets_from_stream, validate_publish_packet, SolarParser
from src.siseli_bridge import parsers as parser_module
from src.siseli_bridge import state as shared_state

class TestParsers(unittest.TestCase):
    def setUp(self):
        self._last_state_backup = dict(shared_state.LAST_STATE)

    def tearDown(self):
        shared_state.LAST_STATE.clear()
        shared_state.LAST_STATE.update(self._last_state_backup)

    def test_decode_remaining_length_single_byte(self):
        # Length 5 takes 1 byte
        buf = b'\x03\x05\x01\x02\x03\x04\x05'
        val, idx = decode_remaining_length(buf, 1)
        self.assertEqual(val, 5)
        self.assertEqual(idx, 2)

    def test_decode_remaining_length_multi_byte(self):
        # Length 321 evaluates to \xc1\x02
        buf = b'\x03\xc1\x02' + b'x' * 321
        val, idx = decode_remaining_length(buf, 1)
        self.assertEqual(val, 321)
        self.assertEqual(idx, 3)

    def test_validate_publish_packet_valid(self):
        # Type 3 (Publish), Length 6 -> total 8 bytes
        # Topic len is 3 ("a/b") -> 97, 47, 98 -> \x00\x03a/b
        packet = b'\x30\x06\x00\x03a/b\x99'
        self.assertTrue(validate_publish_packet(packet))

    def test_validate_publish_packet_invalid_type(self):
        packet = b'\x40\x06\x00\x03a/b\x99' # Type 4
        self.assertFalse(validate_publish_packet(packet))

    def test_solar_parser_safe_b64decode(self):
        self.assertEqual(SolarParser._safe_b64decode("dGVzdA=="), b"test")
        self.assertEqual(SolarParser._safe_b64decode("dGVzdA"), b"test")
        self.assertIsNone(SolarParser._safe_b64decode(""))

    def test_stream_assembler(self):
        stream = bytearray(b'\x30\x06\x00\x03a/b\x99') # Valid Pub
        stream.extend(b'\x30\x06') # Partial Pub
        
        packets = extract_mqtt_packets_from_stream(stream)
        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0], b'\x30\x06\x00\x03a/b\x99')
        
        # Assert partial bytes were properly left intact in stream
        self.assertEqual(stream, bytearray(b'\x30\x06'))

    def test_scale_main_power_uses_count_only(self):
        with mock.patch("src.siseli_bridge.parsers.INVERTER_COUNT", 3):
            self.assertEqual(SolarParser._scale_main_power(100), 300)

    def test_ascii_schema_normalizes_software_version(self):
        state = SolarParser._try_ascii_schema({
            "hR6Y": b"(0010.11 20250630 14)"
        })

        self.assertEqual(state["firmware_version"], "0010.11")
        self.assertEqual(state["software_version"], "10.11")

    def test_ascii_schema_rounds_output_set_frequency_to_app_style(self):
        state = SolarParser._try_ascii_schema({
            "2l0E": b"(229.8 49.9 252 129 2 24 11000 006.1 0044)"
        })

        self.assertEqual(state["out_hz"], 49.9)
        self.assertEqual(state["output_set_frequency"], 50)

    def test_ascii_schema_93vq_preset_sets_charging_light_to_flicker(self):
        state = SolarParser._try_ascii_schema({
            "93VQ": b"(1 050 010 13310110230 011 1 1 0 1 1 015 035 050 025 056.4 056.4 042.0 020 0 0)"
        })

        self.assertEqual(state["charging_light_status"], "Flicker")
        self.assertEqual(state["mains_light_status"], "Flicker")

    def test_ascii_schema_eo8w_preset_sets_charging_light_to_flicker(self):
        state = SolarParser._try_ascii_schema({
            "eo8w": b"(00 B0100000000000 20211002110B117020000)"
        })

        self.assertEqual(state["charging_light_status"], "Flicker")
        self.assertEqual(state["mains_light_status"], "Flicker")

    def test_ascii_schema_parses_bms_average_temperature_from_yavb_tail(self):
        state = SolarParser._try_ascii_schema({
            "Yavb": b"(04 1001100000000000 042.0 057.6 195.0 054 0022.3 0000.0 02921 000000 18.95)"
        })

        self.assertEqual(state["bms_current_soc"], 54)
        self.assertEqual(state["bms_charging_current_a"], 22.3)
        self.assertEqual(state["bms_discharge_current_a"], 0.0)
        self.assertEqual(state["bms_avg_temp_c"], 18.95)

    def test_ascii_schema_yavb_without_tail_keeps_bms_average_temperature_absent(self):
        state = SolarParser._try_ascii_schema({
            "Yavb": b"(04 1001100000000000 042.0 057.6 195.0 054 0022.3 0000.0 02921 000000)"
        })

        self.assertNotIn("bms_avg_temp_c", state)

    def test_binary_ogbu_matches_verified_portal_telemetry(self):
        # Captured from a real dev_rpc_reply.  The portal reported 0.0 V/Hz
        # input, 120.0 V / 60.0 Hz output, 52.6 V battery and 95% SOC.
        raw = base64.b64decode(
            "VlBIQlEMBAAAAAAAAAACCjwAAAAAsARYAg4CXwABKRQIbQMGBAEBQAAEKRR9fX19fX0CAgEBMhSOjnR4iPACAgEDAQICAgAAAXiLBgMCCjBQUHwCAEg="
        )
        state = SolarParser._try_ascii_schema({"OgBU": raw})

        self.assertEqual(state["firmware_version"], "2.10")
        self.assertEqual(state["model_code"], "60")
        self.assertEqual(state["grid_v"], 0.0)
        self.assertEqual(state["grid_hz"], 0.0)
        self.assertEqual(state["out_v"], 120.0)
        self.assertEqual(state["out_hz"], 60.0)
        self.assertEqual(state["bat_v"], 52.6)
        self.assertEqual(state["bat_cap"], 95)
        self.assertEqual(state["bms_current_soc"], 95)
        self.assertEqual(state["load_pct"], 1)
        self.assertEqual(state["inverter_temperature_c"], 41.0)
        self.assertEqual(state["pv_v"], 64.0)
        self.assertEqual(state["controller_charging_current_a"], 4.0)

    def test_binary_ogbu_maps_verified_controller_status(self):
        # Captured with the Siseli table showing: 26% load, 42 C device,
        # inversion mode, four batteries, controller 1.01 / 60 V / 1 A / 40 C.
        raw = base64.b64decode(
            "VlBIQlEMBAAAAAAAAAACCjwAAAAArgRYAg0CVwAaKhQEbgMGBAEBPAABKBR9fX19fX0CAgEBMhSOjnR4iPACAgEDAQICAgADAXiLBgMCCjBQUHwCAE8="
        )
        state = SolarParser._try_ascii_schema({"OgBU": raw})

        self.assertEqual(state["bat_cap"], 87)
        self.assertEqual(state["load_pct"], 26)
        self.assertEqual(state["inverter_temperature_c"], 42.0)
        self.assertEqual(state["status_code"], 20)
        self.assertEqual(state["mode"], "Inversion Mode")
        self.assertEqual(state["bat_series_count"], 4.0)
        self.assertEqual(state["controller_program_version"], "1.01")
        self.assertEqual(state["pv_v"], 60.0)
        self.assertEqual(state["controller_charging_current_a"], 1.0)
        self.assertEqual(state["pv_current_a"], 1.0)
        self.assertEqual(state["pv_w"], 52)
        self.assertEqual(state["generation_power_w"], 52)
        self.assertEqual(state["controller_temp_c"], 40.0)
        self.assertEqual(state["controller_status_code"], 20)

    def test_binary_ogbu_maps_operation_code_six_to_inversion_mode(self):
        raw = base64.b64decode(
            "VlBIQlEMBAAAAAAAAAACCjwAAAAArgRYAg8CVQAIKRQGbgMGBAEBUwAAKBR9fX19fX0CAgEBMhSOjnR4iPACAgEDAQICAgABAXiLBgMCCjBQUHwCAFI="
        )
        state = SolarParser._try_ascii_schema({"OgBU": raw})

        self.assertEqual(state["mode"], "Inversion Mode")
        self.assertEqual(state["load_pct"], 8)
        self.assertEqual(state["pv_v"], 83.0)

    def test_binary_ogbu_derives_load_power_and_battery_discharge(self):
        # Captured while the portal showed 8% load, 52.8 V battery and 400 W
        # AC output. At 5 kW rated output: 8% = 400 W; 400 / 52.8 = 7.58 A.
        raw = base64.b64decode(
            "VlBIQlEMBAAAAAAAAAACCjwAAAAArARYAhACVQAIKBQGbgMGBAEBUwAAJxR9fX19fX0CAgEBMhSOjnR4iPACAgEDAQICAgABAXiLBgMCCjBQUHwCAE8="
        )
        state = SolarParser._try_ascii_schema({"OgBU": raw})

        self.assertEqual(state["load_pct"], 8)
        self.assertEqual(state["load_w"], 400)
        self.assertEqual(state["dischg_current"], 7.58)
        self.assertEqual(state["bms_discharge_current_a"], 7.58)
        self.assertEqual(state["battery_status"], "Discharge")
        self.assertEqual(state["pv_temp"], 39.0)

    def test_binary_ogbu_truncated_31_bytes_does_not_crash(self):
        """Fix 1: a 31-byte VPHBQ block must not raise IndexError.

        Previously the guard was ``len > 30`` but the code indexed [31] and
        [32], so a 31- or 32-byte block raised IndexError (swallowed by the
        broad handler, silently discarding all telemetry).  With staged
        guards, a 31-byte block yields load_pct and inverter_temperature_c
        but skips status_code and mode.
        """
        # Build a 31-byte VPHBQ block: 5-byte header + 26 bytes of data.
        raw = b"VPHBQ" + b"\x00" * 26
        self.assertEqual(len(raw), 31)
        state = SolarParser._try_ascii_schema({"OgBU": raw})
        # Should not crash; should yield the fields up to index 30.
        self.assertIn("load_pct", state)
        self.assertIn("inverter_temperature_c", state)
        # status_code and mode require indices 31 and 32, absent at len 31.
        self.assertNotIn("status_code", state)
        self.assertNotIn("mode", state)

    def test_binary_ogbu_truncated_32_bytes_does_not_crash(self):
        """Fix 1: a 32-byte VPHBQ block must yield status_code but not mode."""
        raw = b"VPHBQ" + b"\x00" * 27
        self.assertEqual(len(raw), 32)
        state = SolarParser._try_ascii_schema({"OgBU": raw})
        self.assertIn("load_pct", state)
        self.assertIn("inverter_temperature_c", state)
        self.assertIn("status_code", state)
        # mode requires index 32, absent at len 32.
        self.assertNotIn("mode", state)

    def test_binary_ogbu_truncated_29_bytes_yields_no_compact_fields(self):
        """Fix 1: a 29-byte block (len > 29 is False) skips all compact fields."""
        raw = b"VPHBQ" + b"\x00" * 24
        self.assertEqual(len(raw), 29)
        state = SolarParser._try_ascii_schema({"OgBU": raw})
        # Core fields from the >= 28 block are still present.
        self.assertIn("bat_v", state)
        # Compact fields start at index 29, absent at len 29 (guard is > 29).
        self.assertNotIn("load_pct", state)

    def test_pj7858503_captured_subblocks_decode_cleanly(self):
        """Verify genuine PJ7858503 Slave 5 Modbus frames decode all core & diagnostic sensors."""
        blocks = {
            "PS4Z": bytes.fromhex(
                "05032804007508f801000000001b026400000000007508f801c703110310000f000100f401040000000200f1bc"
            ),
            "hIg6": bytes.fromhex("05031070177017e6001a00e001e600f4011a00e8b9"),
            "Sgx0": bytes.fromhex(
                "05033a010001000100030000007800e6002800cc011c0234021c02a40144021e0000001e0066150100030003000000000000000a00010000007d074e01191d"
            ),
            "seO5": bytes.fromhex("0503026615a3eb"),
            "aKuG": bytes.fromhex("05031687074d010500000014013e01580100000000000000000758"),
            "ZMnp": bytes.fromhex("05030ea2040000ae040000000000009b003eb5"),
        }
        state = SolarParser._try_pj7858503_modbus(blocks)
        self.assertEqual(state["model_code"], "PJ7858503")
        self.assertEqual(state["mode_code"], 4)
        self.assertEqual(state["mode"], "Line / Grid Mode")
        self.assertEqual(state["grid_v"], 216.5)
        self.assertEqual(state["grid_hz"], 50.4)
        self.assertEqual(state["pv_v"], 0.0)
        self.assertEqual(state["pv_w"], 0)
        self.assertEqual(state["bat_v"], 53.9)
        self.assertEqual(state["bat_cap"], 100)
        self.assertEqual(state["bms_current_soc"], 100)
        self.assertEqual(state["out_v"], 216.5)
        self.assertEqual(state["out_v_l1"], 118.6)
        self.assertEqual(state["out_v_l2"], 119.8)
        self.assertEqual(state["out_hz"], 50.4)
        self.assertEqual(state["load_va"], 967)
        self.assertEqual(state["load_w"], 785)
        self.assertEqual(state["load_pct"], 16)
        self.assertEqual(state["rated_power_w"], 6000)
        self.assertEqual(state["bat_series_count"], 4.0)
        self.assertEqual(state["runtime_hours"], 91.3)
        self.assertEqual(state["bulk_charge_voltage_v"], 56.4)
        self.assertEqual(state["float_charge_voltage_v"], 54.0)
        self.assertEqual(state["battery_cutoff_voltage_v"], 42.0)
        self.assertEqual(state["max_charge_current_a"], 120)
        self.assertEqual(state["max_grid_charge_current_a"], 40)
        self.assertEqual(state["charger_source_priority"], "Solar first")
        self.assertEqual(state["output_source_priority"], "Solar first (SUB)")
        self.assertEqual(state["bus_voltage_v"], 192.7)
        self.assertEqual(state["inverter_temperature_c"], 33.3)
        self.assertEqual(state["controller_temp_c"], 31.8)

    def test_pj7858503_unnamed_rpc_reply_r8bv_and_crc_check(self):
        """Verify bare 'co' dev_rpc_reply (i=504) auto-detects 73-reg r8BV frame and rejects bad CRC."""
        # Build a synthetic 73-word (0x1195..0x11DD) US split-phase 120V/60Hz 6000W r8BV reply
        regs = [0] * 73
        regs[0] = 3       # Battery Mode
        regs[1] = 0       # grid_v = 0.0 V
        regs[2] = 0       # grid_hz = 0.0 Hz
        regs[3] = 1850    # pv_v = 185.0 V
        regs[4] = 1420    # pv_w = 1420 W
        regs[5] = 528     # bat_v = 52.8 V
        regs[6] = 88      # SOC = 88 %
        regs[7] = 15      # chg = 15 A
        regs[8] = 0       # dischg = 0 A
        regs[9] = 1201    # out_v = 120.1 V
        regs[10] = 600    # out_hz = 60.0 Hz
        regs[11] = 650    # load_va = 650 VA
        regs[12] = 610    # load_w = 610 W
        regs[13] = 10     # load_pct = 10 %
        regs[21] = 6000   # rated_power_w = 6000 W (0x11AA)
        # regs[34] = 0x11B7 (4535 settings flags): bit 1 (0x0002) = Power Saving Mode ON
        regs[34] = 0x00FB
        regs[52] = 5478   # fw = 54.78 (0x11C9)
        regs[63] = 365    # inverter_temperature_c = 36.5 C (0x11D4)
        regs[67] = 342    # controller_temp_c = 34.2 C (0x11D8)

        body = bytearray([0x05, 0x03, 0x92])
        for w in regs:
            body.extend(int(w).to_bytes(2, "little"))
        # Append Modbus CRC-16
        crc = 0xFFFF
        for byte in body:
            crc ^= byte
            for _ in range(8):
                crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
        body.extend(crc.to_bytes(2, "little"))

        co_b64 = base64.b64encode(bytes(body)).decode("ascii")
        rpc_obj = {"c": 5, "i": 504, "e": 0, "b": {"co": co_b64, "no": 0}}
        pairs = SolarParser._walk_for_blocks(rpc_obj)
        self.assertEqual(pairs, [("r8BV", co_b64)])

        state = SolarParser._try_pj7858503_modbus({"r8BV": bytes(body)})
        self.assertEqual(state["mode"], "Battery Mode")
        self.assertEqual(state["out_v"], 120.1)
        self.assertEqual(state["out_hz"], 60.0)
        self.assertEqual(state["pv_v"], 185.0)
        self.assertEqual(state["pv_w"], 1420)
        self.assertEqual(state["bat_v"], 52.8)
        self.assertEqual(state["bat_cap"], 88)
        self.assertEqual(state["battery_status"], "Charge")
        self.assertEqual(state["load_w"], 610)
        self.assertEqual(state["rated_power_w"], 6000)
        self.assertEqual(state["inverter_temperature_c"], 36.5)
        self.assertEqual(state["power_saving_mode"], "ON")

        # Mode 5 (Charging Mode with AC output off, status_code=0) must NOT report Fault Mode
        regs[0] = 5
        regs[9] = 0       # out_v = 0.0 V (AC inverter stage off)
        regs[10] = 0      # out_hz = 0.0 Hz
        regs[28] = 0      # 0x11B1 status_code = 0 (no fault)
        body_chg = bytearray([0x05, 0x03, 0x92])
        for w in regs:
            body_chg.extend(int(w).to_bytes(2, "little"))
        crc = 0xFFFF
        for byte in body_chg:
            crc ^= byte
            for _ in range(8):
                crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
        body_chg.extend(crc.to_bytes(2, "little"))
        chg_state = SolarParser._try_pj7858503_modbus({"r8BV": bytes(body_chg)})
        self.assertEqual(chg_state["mode"], "Charging Mode")
        self.assertEqual(chg_state["status_code"], 0)
        self.assertEqual(chg_state["active_warning"], "Normal")
        self.assertEqual(chg_state["out_v_l1"], 0.0)
        self.assertEqual(chg_state["out_v_l2"], 0.0)

        # Non-zero status_code (0x11B1 > 0, e.g. 0x0008 Battery Voltage Low) must override mode to Fault Mode
        regs[28] = 0x0008
        body_flt = bytearray([0x05, 0x03, 0x92])
        for w in regs:
            body_flt.extend(int(w).to_bytes(2, "little"))
        crc = 0xFFFF
        for byte in body_flt:
            crc ^= byte
            for _ in range(8):
                crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
        body_flt.extend(crc.to_bytes(2, "little"))
        flt_state = SolarParser._try_pj7858503_modbus({"r8BV": bytes(body_flt)})
        self.assertEqual(flt_state["mode"], "Fault Mode")
        self.assertEqual(flt_state["status_code"], 0x0008)
        self.assertEqual(flt_state["active_warning"], "Fault: Battery Voltage Low")

        # Live-verified Warning register 0x11B2 (YVs1 = 0x2000 / 8192 = BMS Communication Lost Code 61) with status_code=0
        regs[28] = 0       # 0x11B1 status_code = 0
        regs[29] = 0x2000  # 0x11B2 warning_code = 8192 (0x2000 BMS Communication Lost)
        body_warn = bytearray([0x05, 0x03, 0x92])
        for w in regs:
            body_warn.extend(int(w).to_bytes(2, "little"))
        crc = 0xFFFF
        for byte in body_warn:
            crc ^= byte
            for _ in range(8):
                crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
        body_warn.extend(crc.to_bytes(2, "little"))
        warn_state = SolarParser._try_pj7858503_modbus({"r8BV": bytes(body_warn)})
        self.assertEqual(warn_state["status_code"], 0)
        self.assertEqual(warn_state["warning_code"], 8192)
        self.assertEqual(warn_state["active_warning"], "BMS Communication Lost (Code 61)")
        self.assertNotEqual(warn_state["mode"], "Fault Mode")

        # Standalone Oqjx (0x11EA) event frame
        oqjx_body = bytearray([0x05, 0x03, 0x02, 0x01, 0x00])
        crc = 0xFFFF
        for byte in oqjx_body:
            crc ^= byte
            for _ in range(8):
                crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
        oqjx_body.extend(crc.to_bytes(2, "little"))
        evt_state = SolarParser._try_pj7858503_modbus({"Oqjx": bytes(oqjx_body)})
        self.assertEqual(evt_state["event_code"], 1)
        self.assertEqual(evt_state["active_warning"], "Event 0x0001 (1)")

        # Corrupting CRC must cause rejection
        corrupted = bytearray(body)
        corrupted[-1] ^= 0xFF
        self.assertIsNone(SolarParser._extract_modbus_words(bytes(corrupted)))

    def test_pow_lvm6k_sp_captured_probe_frames_crc(self):
        """Verify CRC-16 on the three live Modbus replies captured from user's POW-LVM6K-SP."""
        for b64_frame, expected_val in [
            ("BQMCAgBI5A==", 2),
            ("BQMCcBcsSg==", 6000),
            ("BQMCBQBK1A==", 5),
        ]:
            raw = base64.b64decode(b64_frame)
            words = SolarParser._extract_modbus_words(raw)
            self.assertEqual(words, [expected_val])

    def test_captured_modbus_exception_reply_and_writable_registers(self):
        """Verify captured write replies ('BYaCwIM=' & 'BQYToAAK7ww=') and 5017/5018/5022/5024/5029 controls."""
        from src.siseli_bridge.proxy import DummySiseliCloud

        with mock.patch.dict(sys.modules, {"paho": mock.MagicMock(), "paho.mqtt": mock.MagicMock(), "paho.mqtt.client": mock.MagicMock()}):
            from src.siseli_bridge import mqtt as mqtt_mod
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["max_grid_charge_current_a"]["reg"], 0x13A0)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["max_charge_current_a"]["reg"], 0x139E)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["bulk_charge_voltage_v"]["reg"], 0x13A3)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["bulk_charge_voltage_v"]["scale"], 10)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["float_charge_voltage_v"]["reg"], 0x13A4)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["float_charge_voltage_v"]["scale"], 10)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["battery_cutoff_voltage_v"]["reg"], 0x13A5)
            self.assertEqual(mqtt_mod.PJ7858503_NUMBER_CONTROLS["battery_cutoff_voltage_v"]["scale"], 10)
            self.assertEqual(mqtt_mod.PJ7858503_SELECT_CONTROLS["charger_source_priority"]["reg"], 0x1399)
            self.assertEqual(mqtt_mod.PJ7858503_SELECT_CONTROLS["output_source_priority"]["reg"], 0x139A)
            self.assertEqual(mqtt_mod.PJ7858503_SWITCH_CONTROLS["power_saving_mode"]["reg"], 0x138B)

        # Captured exception reply with big-endian CRC-16 (0xC083)
        exc_payload = b'\x00{"b":{"sa":"","co":"BYaCwIM=","no":0}}'
        pairs = SolarParser._walk_for_blocks({"b": {"sa": "", "co": "BYaCwIM=", "no": 0}})
        self.assertEqual(pairs, [("MODBUS_WRITE_ACK", "BYaCwIM=")])
        self.assertTrue(SolarParser.parse_payload(exc_payload, source_topic="dtu/1/pub/service/dev_rpc_reply"))

        # Captured live success echo for 0x13A0=10 ('BQYToAAK7ww=' = 05 06 13 A0 00 0A EF 0C)
        ok_pairs = SolarParser._walk_for_blocks({"b": {"sa": "", "co": "BQYToAAK7ww=", "no": 0}})
        self.assertEqual(ok_pairs, [("MODBUS_WRITE_ACK", "BQYToAAK7ww=")])

        variants = DummySiseliCloud.build_modbus_write_variants(0x13A5, 450)
        self.assertEqual([label for label, _ in variants], ["FC=0x06 BE", "FC=0x10 BE"])
        for label, frame in variants:
            self.assertTrue(SolarParser._verify_modbus_crc16(frame), f"Bad CRC on {label}")

if __name__ == '__main__':
    unittest.main()
