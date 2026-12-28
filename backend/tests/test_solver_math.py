"""Unit tests for the pure-math pieces of the solver (no GPU / Sionna needed).

Run with:  .venv/bin/python -m unittest discover backend/tests
"""
import math
import unittest

import numpy as np

from backend.models import BuildingFootprint, CIRRequest, ENUVector, MobilityRequest, PropagationPath, Receiver, Transmitter
from backend.scene_export import _position as _export_position
from backend.solver import (
    _az_el,
    _beam_target,
    _beamform,
    _build_paths,
    _channel_metrics,
    _coverage_stats,
    _default_threshold,
    _device_positions,
    _empty_metrics,
    _mobility_kinematics,
    _mobility_step,
    _notebook_tau_shape,
    _path_type,
    _rx_path_power,
    _TxSpec,
    _uniform_array_size,
)


def _path(power_dbm: float, delay_ns: float, ptype: str = "LOS") -> PropagationPath:
    return PropagationPath(
        id="p", points=[ENUVector(x=0, y=0, z=0), ENUVector(x=1, y=0, z=0)],
        type=ptype, order=0 if ptype == "LOS" else 1, distance=1.0,
        pathLossDb=0.0, receivedPowerDbm=power_dbm, delayNs=delay_ns,
    )


class TestPathInspection(unittest.TestCase):
    def test_signed_doppler_survives_power_sorting_and_invalid_values_are_missing(self):
        angles = np.zeros(3)
        paths, maximum = _build_paths(
            np.ones(3, dtype=bool), np.array([2e-9, 3e-9, 6e-9]), np.array([[1, 3, 2]]),
            np.array([7.5, -22, np.nan]), np.zeros((0, 3)), np.zeros((0, 3, 3)),
            angles, angles, angles, angles, [0, 0, 1], [2, 0, 1], 0.0,
        )
        self.assertEqual(maximum, 22)
        self.assertEqual([(p.id, p.dopplerHz) for p in paths],
                         [("path_1", -22), ("path_2", None), ("path_0", 7.5)])


class TestAzEl(unittest.TestCase):
    def test_zenith_maps_to_elevation(self):
        # theta is the zenith angle: 0 rad = straight up = +90 deg elevation.
        _, el = _az_el(0.0, 0.0)
        self.assertAlmostEqual(el, 90.0)
        _, el = _az_el(math.pi / 2, 0.0)
        self.assertAlmostEqual(el, 0.0)

    def test_azimuth_convention_clockwise_from_north(self):
        # Sionna phi is measured from East, CCW. App: from North, CW.
        az, _ = _az_el(math.pi / 2, 0.0)            # pointing East
        self.assertAlmostEqual(az, 90.0)
        az, _ = _az_el(math.pi / 2, math.pi / 2)    # pointing North
        self.assertAlmostEqual(az, 0.0)
        az, _ = _az_el(math.pi / 2, math.pi)        # pointing West
        self.assertAlmostEqual(az, -90.0)

    def test_nan_angles_return_none(self):
        self.assertEqual(_az_el(float("nan"), 0.0), (None, None))


class TestBeamTarget(unittest.TestCase):
    def test_north_and_east(self):
        # az=0 → North (+y), az=90 → East (+x); elevation raises z.
        t = _beam_target([0, 0, 10], 0.0, 0.0)
        self.assertAlmostEqual(t[0], 0.0, places=6)
        self.assertGreater(t[1], 0.0)
        self.assertAlmostEqual(t[2], 10.0, places=6)
        t = _beam_target([0, 0, 10], 90.0, 0.0)
        self.assertGreater(t[0], 0.0)
        self.assertAlmostEqual(t[1], 0.0, places=4)
        t = _beam_target([0, 0, 10], 0.0, 90.0)
        self.assertAlmostEqual(t[2], 110.0, places=4)


class TestBeamform(unittest.TestCase):
    def test_coherent_sum_gain(self):
        # 4 antennas, 2 paths, all-ones coefficients (antenna-major layout):
        # coherent sum / sqrt(4) = 2.0 per path (i.e. +6 dB array gain in power).
        a = np.ones(4 * 2, dtype=complex)
        out = _beamform(a, 4, 2)
        self.assertEqual(out.shape, (1, 2))
        np.testing.assert_allclose(out[0], [2.0, 2.0])

    def test_single_antenna_identity(self):
        a = np.array([1 + 1j, 2 - 1j])
        np.testing.assert_allclose(_beamform(a, 1, 2), a[None, :])

    def test_preserves_receive_port_axis(self):
        # 3 Rx ports × 2 Tx ports × 2 paths. Tx ports combine coherently, while
        # each physical Rx port remains separate.
        a = np.ones((3, 2, 2), dtype=complex)
        out = _beamform(a, 2, 2)
        self.assertEqual(out.shape, (3, 2))
        np.testing.assert_allclose(out, math.sqrt(2))

    def test_rejects_incompatible_shape(self):
        with self.assertRaises(ValueError):
            _beamform(np.ones(5), 2, 2)


class TestReceivePortPower(unittest.TestCase):
    def test_sum_of_physical_port_powers(self):
        # Two equal receive ports yield 2× signal power (+3.0103 dB), without
        # any separately injected analytic array gain.
        a = np.array([[1.0, 2.0], [1.0j, -2.0j]])
        power, reference = _rx_path_power(a)
        np.testing.assert_allclose(power, [2.0, 8.0])
        np.testing.assert_allclose(np.abs(reference), [1.0, 2.0])

    def test_single_port_identity(self):
        a = np.array([1 + 1j, 2 - 1j])
        power, reference = _rx_path_power(a)
        np.testing.assert_allclose(power, np.abs(a) ** 2)
        np.testing.assert_allclose(reference, a)


class TestCirDeviceSelection(unittest.TestCase):
    @staticmethod
    def _tx(device_id: str, size=(2, 1)):
        return Transmitter(
            id=device_id, enu=ENUVector(x=0, y=0, z=0),
            antennaArraySize=size,
        )

    @staticmethod
    def _rx(device_id: str, size=(1, 1)):
        return Receiver(
            id=device_id, enu=ENUVector(x=1, y=0, z=0),
            antennaArraySize=size,
        )

    def test_request_accepts_multi_device_and_legacy_forms(self):
        txs = [self._tx("tx1"), self._tx("tx2")]
        rxs = [self._rx("rx1"), self._rx("rx2")]
        multi = CIRRequest(txs=txs, rxs=rxs, buildings=[])
        self.assertEqual([tx.id for tx in multi.transmitters()], ["tx1", "tx2"])
        self.assertEqual([rx.id for rx in multi.receivers()], ["rx1", "rx2"])

        legacy = CIRRequest(tx=txs[0], rx=rxs[0], buildings=[])
        self.assertEqual(legacy.transmitters()[0].id, "tx1")
        self.assertEqual(legacy.receivers()[0].id, "rx1")

    def test_request_rejects_missing_devices(self):
        request = CIRRequest(buildings=[])
        with self.assertRaisesRegex(ValueError, "txs.*tx"):
            request.transmitters()
        with self.assertRaisesRegex(ValueError, "rxs.*rx"):
            request.receivers()

    def test_multi_device_csv_is_rejected(self):
        request = CIRRequest(
            txs=[self._tx("tx1"), self._tx("tx2")],
            rxs=[self._rx("rx1")],
            buildings=[],
            format="cir_csv",
        )
        with self.assertRaisesRegex(ValueError, "CSV export supports one"):
            request.validate_format_scope()
        request.format = "cir_npz"
        request.validate_format_scope()

    def test_uniform_array_validation(self):
        self.assertEqual(
            _uniform_array_size([self._tx("tx1"), self._tx("tx2")], "Transmitter"),
            (2, 1),
        )
        with self.assertRaisesRegex(ValueError, "matching antennaArraySize"):
            _uniform_array_size(
                [self._tx("tx1", (2, 1)), self._tx("tx2", (4, 1))],
                "Transmitter",
            )

    def test_synthetic_tau_broadcast_matches_notebook_axes(self):
        a = np.zeros((2, 3, 4, 5, 7, 1), dtype=complex)
        tau_geometric = np.arange(2 * 4 * 7).reshape(2, 4, 7)
        tau = _notebook_tau_shape(a, tau_geometric)
        self.assertEqual(tau.shape, a.shape[:-1])
        np.testing.assert_array_equal(tau[:, 0, :, 0, :], tau_geometric)
        np.testing.assert_array_equal(tau[:, -1, :, -1, :], tau_geometric)


class TestChannelMetrics(unittest.TestCase):
    def test_empty(self):
        m = _channel_metrics([])
        self.assertEqual(m.numPaths, 0)
        self.assertEqual(m.losStatus, "NLOS")
        self.assertEqual(m, _empty_metrics())

    def test_total_power_is_linear_sum(self):
        # Two equal -60 dBm paths → total = -60 + 10*log10(2) ≈ -56.99 dBm.
        m = _channel_metrics([_path(-60, 100), _path(-60, 200, "Reflection")])
        self.assertAlmostEqual(m.totalRxPowerDbm, -60 + 10 * math.log10(2), places=6)
        self.assertEqual(m.numPaths, 2)
        self.assertEqual(m.losStatus, "LOS")
        self.assertEqual(m.strongestPathPowerDbm, -60)

    def test_rms_delay_spread(self):
        # Equal powers at 100 ns and 200 ns → mean 150, RMS spread 50 ns.
        m = _channel_metrics([_path(-60, 100), _path(-60, 200, "Reflection")])
        self.assertAlmostEqual(m.rmsDelaySpreadNs, 50.0, places=6)

    def test_nlos_when_no_los_path(self):
        m = _channel_metrics([_path(-70, 100, "Reflection")])
        self.assertEqual(m.losStatus, "NLOS")


class TestMobilityAggregation(unittest.TestCase):
    def setUp(self):
        self.specs = [
            _TxSpec(pos=[0, 0, 10], beam=None, power_dbm=30, id="tx1", name="Tx 1"),
            _TxSpec(pos=[10, 0, 10], beam=None, power_dbm=30, id="tx2", name="Tx 2"),
        ]

    def test_sum_is_noncoherent_power_and_has_no_joint_delay_spread(self):
        # Widely separated delay origins would create a huge but meaningless
        # cross-Tx delay spread if independent cells were merged as one channel.
        step = _mobility_step(
            0, [1, 2, 1.5], self.specs,
            [([_path(-60, 0)], 100.0), ([_path(-60, 1_000_000)], 200.0)],
            "sum",
        )
        self.assertAlmostEqual(step.receivedPowerDbm, -60 + 10 * math.log10(2), places=6)
        self.assertFalse(step.rmsDelaySpreadValid)
        self.assertEqual(step.rmsDelaySpreadNs, 0.0)
        self.assertEqual(step.numPaths, 2)
        self.assertIsNone(step.servingTxId)
        self.assertEqual([metric.rmsDelaySpreadNs for metric in step.perTx], [0.0, 0.0])

    def test_best_server_preserves_serving_link_metrics(self):
        step = _mobility_step(
            0, [1, 2, 1.5], self.specs,
            [([_path(-70, 0)], 100.0), ([_path(-60, 10)], 200.0)],
            "best_server",
        )
        self.assertEqual(step.servingTxId, "tx2")
        self.assertTrue(step.rmsDelaySpreadValid)
        self.assertAlmostEqual(step.receivedPowerDbm, -60.0)
        self.assertEqual(step.maxDopplerHz, 200.0)

    def test_sum_does_not_add_no_path_sentinels(self):
        empty_step = _mobility_step(
            0, [1, 2, 1.5], self.specs,
            [([], 0.0), ([], 0.0)],
            "sum",
        )
        self.assertEqual(empty_step.receivedPowerDbm, -200.0)
        self.assertEqual(empty_step.numPaths, 0)
        self.assertEqual(empty_step.losStatus, "NLOS")
        self.assertFalse(empty_step.rmsDelaySpreadValid)

        weak_reachable_step = _mobility_step(
            0, [1, 2, 1.5], self.specs,
            [([_path(-250, 0)], 0.0), ([], 0.0)],
            "sum",
        )
        self.assertAlmostEqual(weak_reachable_step.receivedPowerDbm, -250.0)
        self.assertEqual(weak_reachable_step.numPaths, 1)

    def test_a3_uses_path_counts_instead_of_a_power_cutoff(self):
        powers = [(-250, None), (-240, -220), (-240, -220), (None, None), (None, -200)]
        positions = [[i, 0, 1.5] for i in range(len(powers))]
        steps = [_mobility_step(i, pos, self.specs, [
            ([_path(power, 0)] if power is not None else [], 0) for power in row
        ], "sum") for i, (pos, row) in enumerate(zip(positions, powers))]
        from backend.handover import analyze_handover
        from backend.models import HandoverConfig

        # Keep the single-observation case. The half-second before it cannot
        # count toward TTT, and the subsequent outage clears the candidate.
        one = analyze_handover([s.perTx for s in (steps[0], *steps[2:])],
                               [0, 0.5, 0.5, 0.5], HandoverConfig())
        self.assertEqual(one.servingTxIds, ["tx1", "tx1", None, "tx2"])
        self.assertEqual(one.handoverCount, 0)
        self.assertEqual(one.instantaneousChangeCount, 1)
        result = analyze_handover([s.perTx for s in steps], [0] + [0.5] * 4, HandoverConfig())
        self.assertEqual(result.servingTxIds, ["tx1", "tx1", "tx2", None, "tx2"])
        self.assertEqual(result.events[0].firstQualifiedStep, 1)
        self.assertEqual(result.events[0].elapsedMs, 500)
        self.assertEqual(result.handoverCount, 1)
        self.assertEqual(result.instantaneousChangeCount, 1)


class TestDeviceElevation(unittest.TestCase):
    def setUp(self):
        self.point = ENUVector(x=2, y=2, z=0)
        self.ground = BuildingFootprint(
            id="slope", category="terrain", kind="mesh", rfRole="ground", enuPoints=[], height=0,
            mesh={"vertices": [0, 0, 0, 4, 0, 4, 4, 4, 4, 0, 4, 0], "triangles": [0, 1, 2, 0, 2, 3]},
        )
        self.building = BuildingFootprint(
            id="roof", category="building", baseZ=7, height=12,
            enuPoints=[ENUVector(x=x, y=y, z=0) for x, y in [(0, 0), (4, 0), (4, 4), (0, 4)]],
        )

    def test_ground_follows_terrain_under_the_building_in_solver_and_export(self):
        buildings = [self.ground, self.building]
        devices = [
            Receiver(enu=self.point, height=1.5, heightReference="ground"),
            Receiver(enu=self.point, height=5.5, heightReference="enu"),
            Receiver(enu=self.point, height=8.5, heightReference="enu"),
            Receiver(enu=self.point, height=5),
            Receiver(enu=self.point, height=-2, heightReference="enu"),
        ]
        expected = [[2, 2, z] for z in [3.5, 5.5, 8.5, 24, -2]]
        self.assertEqual(_device_positions(devices, buildings), expected)
        self.assertEqual([_export_position(device, buildings) for device in devices], expected)
        self.assertEqual(_device_positions(devices[:1], [self.building]), [[2, 2, 1.5]])

    def test_ground_terrain_gap_reports_the_coordinates(self):
        partial_ground = self.ground.model_copy(
            update={"mesh": self.ground.mesh.model_copy(update={"triangles": [0, 1, 2]})},
        )
        device = Receiver(enu=ENUVector(x=1, y=3, z=0), height=1.5, heightReference="ground")
        with self.assertRaisesRegex(ValueError, r"terrain.*E=1.*N=3"):
            _device_positions([device], [partial_ground])
        with self.assertRaisesRegex(ValueError, r"terrain.*E=1.*N=3"):
            _mobility_kinematics([device.enu], device.height, [partial_ground], 1, "ground")

    def test_legacy_absolute_device_route_offsets_remain_relative_to_the_ue(self):
        points = [self.point.model_copy(update={"z": 2})]
        positions, _ = _mobility_kinematics(points, 5, [self.ground, self.building], 1, "enu")
        self.assertEqual(positions, [[2, 2, 7]])

    def test_absolute_waypoint_frame_keeps_vertical_route_and_speed(self):
        points = [self.point.model_copy(update={"z": 5.5 + i * 0.5}) for i in range(7)]
        request = MobilityRequest(rx=Receiver(enu=self.point), buildings=[self.ground, self.building],
                                  waypoints=points, waypointFrame="ENU_m")
        positions, velocities = _mobility_kinematics(
            request.waypoints, request.rx.height, request.buildings, 1, waypoint_frame=request.waypointFrame,
        )
        self.assertEqual(positions, [[2, 2, 5.5 + i * 0.5] for i in range(7)])
        self.assertEqual(velocities, [[0, 0, 1]] * 7)


class TestPathType(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(_path_type(0, []), "LOS")
        self.assertEqual(_path_type(1, [1]), "Reflection")       # specular only
        self.assertEqual(_path_type(2, [1, 8]), "Diffraction")   # any diffraction
        self.assertEqual(_path_type(2, [1, 2]), "NLOS")          # mixed / diffuse


class TestCoverageStats(unittest.TestCase):
    def test_default_thresholds(self):
        self.assertEqual(_default_threshold("power", None), -90.0)
        self.assertEqual(_default_threshold("sinr", None), 0.0)
        self.assertEqual(_default_threshold("power", -75.0), -75.0)

    def test_served_percent_counts_non_finite_as_unserved(self):
        vals = np.array([-80.0, -100.0, -np.inf, np.nan])
        s = _coverage_stats(vals, "power", -90.0)
        self.assertAlmostEqual(s.servedPercent, 25.0)  # one of four sampled cells
        self.assertEqual(s.minVal, -100.0)
        self.assertEqual(s.maxVal, -80.0)

    def test_empty_grid(self):
        s = _coverage_stats(np.array([]), "sinr", 0.0)
        self.assertEqual(s.servedPercent, 0.0)
        self.assertEqual(s.unit, "dB")


if __name__ == "__main__":
    unittest.main()
