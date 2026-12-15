"""Procedural 3D golden holographic sphere renderer using internal float32 HDR-style compositing (8-bit SDR output)."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Callable

import numpy as np
from PySide6.QtCore import Property, QLineF, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtQuick import QQuickPaintedItem

from app.core.state_machine import AssistantState, SubActivity
from app.ui.animation_controller import AnimationController, HoloVisualParams


LAYER_CORE = 0
LAYER_ORBIT_EQUATOR = 1
LAYER_ORBIT_MERIDIAN = 2
LAYER_ORBIT_MID = 3
LAYER_ORBIT_INNER = 4
LAYER_SPOKE = 5
LAYER_FILAMENT = 6
LAYER_SHELL = 7


def _rot_matrix(rx: float, ry: float, rz: float) -> np.ndarray:
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    mx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=np.float32)
    my = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=np.float32)
    mz = np.array([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
    return (mz @ my @ mx).astype(np.float32)


@dataclass
class HologramDataset:
    """Persistent deterministic 3D geometry modelled on noryx_reference.jpg."""

    positions: np.ndarray        # (N, 3) float32
    layers: np.ndarray           # (N,) uint8
    base_alpha: np.ndarray       # (N,) float32
    heat: np.ndarray             # (N,) float32 (0=deep amber, 1=white-gold)
    phase: np.ndarray            # (N,) float32
    radial_dist: np.ndarray      # (N,) float32
    line_starts: np.ndarray      # (M, 3) float32
    line_ends: np.ndarray        # (M, 3) float32
    line_layers: np.ndarray      # (M,) uint8
    line_alpha: np.ndarray       # (M,) float32


def build_reference_hologram(seed: int = 20261214) -> HologramDataset:
    """Build deterministic multi-layered golden spherical geometry matching reference."""
    rng = np.random.default_rng(seed)
    pos_list: list[np.ndarray] = []
    layer_list: list[np.ndarray] = []
    alpha_list: list[np.ndarray] = []
    heat_list: list[np.ndarray] = []

    line_s_list: list[np.ndarray] = []
    line_e_list: list[np.ndarray] = []
    line_layer_list: list[np.ndarray] = []
    line_alpha_list: list[np.ndarray] = []

    def add_points(
        pts: np.ndarray,
        layer_id: int,
        alp: np.ndarray,
        ht: np.ndarray,
    ) -> None:
        pos_list.append(pts.astype(np.float32))
        layer_list.append(np.full(len(pts), layer_id, dtype=np.uint8))
        alpha_list.append(alp.astype(np.float32))
        heat_list.append(ht.astype(np.float32))

    # 1. Central toroidal aperture ("eye") & concentric inner core rings (~1200 pts)
    n_torus = 460
    ang = rng.uniform(0, 2 * math.pi, n_torus)
    r_torus = 0.088 + rng.normal(0.0, 0.012, n_torus)
    z_torus = rng.normal(0.0, 0.018, n_torus)
    pts_torus = np.column_stack([r_torus * np.cos(ang), r_torus * np.sin(ang), z_torus])
    add_points(pts_torus, LAYER_CORE, rng.uniform(0.55, 0.95, n_torus), rng.uniform(0.80, 1.0, n_torus))

    # Inner concentrated core halo & secondary core rings (0.12 - 0.34 R)
    n_inner = 780
    phi = rng.uniform(0, 2 * math.pi, n_inner)
    costh = rng.uniform(-1.0, 1.0, n_inner)
    sinth = np.sqrt(1.0 - costh ** 2)
    rad = rng.uniform(0.11, 0.35, n_inner)
    pts_inner = np.column_stack([
        rad * sinth * np.cos(phi),
        rad * sinth * np.sin(phi) * 0.90,
        rad * costh * 0.90,
    ])
    t_warm = np.clip((rad - 0.11) / 0.24, 0.0, 1.0)
    add_points(pts_inner, LAYER_CORE, rng.uniform(0.45, 0.95, n_inner), 0.92 - 0.45 * t_warm)

    # 2. Four prominent tilted concentric orbital bands (~2800 pts + bright orbital arcs)
    # Matching reference: sweeping bright upper-equatorial band + steep vertical-right ring + nested orbits
    orbit_specs = [
        (LAYER_ORBIT_EQUATOR, 1080, 0.94, 0.032, 1.24, -0.18, -0.26, 0.78, 1.32),
        (LAYER_ORBIT_MERIDIAN, 820, 0.91, 0.030, 0.30, 1.26, 0.22, 0.72, 1.18),
        (LAYER_ORBIT_MID, 540, 0.62, 0.024, 0.74, 0.56, -0.45, 0.75, 1.05),
        (LAYER_ORBIT_INNER, 400, 0.37, 0.020, -0.58, 0.35, 0.62, 0.82, 1.02),
    ]
    for lid, cnt, rad0, thick, rx, ry, rz, base_h, boost in orbit_specs:
        theta = rng.uniform(0, 2 * math.pi, cnt)
        clump = 0.26 * np.sin(3.0 * theta + lid) + 0.16 * np.cos(5.0 * theta - lid)
        theta = (theta + clump) % (2.0 * math.pi)
        rr = rad0 + rng.normal(0.0, thick, cnt)
        zz = rng.normal(0.0, thick * 0.70, cnt)
        raw = np.column_stack([rr * np.cos(theta), rr * np.sin(theta), zz])
        rot = _rot_matrix(rx, ry, rz)
        pts = raw @ rot.T
        add_points(
            pts,
            lid,
            rng.uniform(0.65, 1.35, cnt) * boost,
            rng.uniform(base_h - 0.22, min(1.0, base_h + 0.22), cnt),
        )

        # Multi-strand concentric orbital rim threads
        for r_off, a_scale in ((0.0, 0.62), (0.022, 0.38), (-0.020, 0.34)):
            n_arc = 96
            a_grid = np.linspace(0.0, 2.0 * math.pi, n_arc + 1)
            arc_raw = np.column_stack([
                (rad0 + r_off) * np.cos(a_grid),
                (rad0 + r_off) * np.sin(a_grid),
                np.zeros(n_arc + 1),
            ])
            arc_pts = (arc_raw @ rot.T).astype(np.float32)
            keep_mask = np.sin(a_grid[:-1] * 3.0 + lid + r_off * 40.0) > -0.45
            line_s_list.append(arc_pts[:-1][keep_mask])
            line_e_list.append(arc_pts[1:][keep_mask])
            m_cnt = int(keep_mask.sum())
            line_layer_list.append(np.full(m_cnt, lid, dtype=np.uint8))
            line_alpha_list.append(rng.uniform(0.32, 0.72, m_cnt).astype(np.float32) * a_scale)

    # 3. Radial structural light spokes / beams (clustered organic shafts, not rigid bicycle spokes)
    beam_angles = [
        (1.88, 0.14, 1.0), (1.94, 0.08, 0.85), (2.02, 0.17, 0.70),
        (0.95, 0.12, 0.90), (1.03, -0.05, 0.72),
        (-1.44, 0.10, 0.92), (-1.51, -0.08, 0.80),
        (-2.22, -0.15, 0.82), (-2.30, 0.10, 0.68),
        (0.18, 0.25, 0.55), (2.78, -0.22, 0.58), (-0.52, 0.30, 0.52),
    ]
    spoke_pts, spoke_alp, spoke_ht = [], [], []
    for az, el, bright in beam_angles:
        dvec = np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)], dtype=np.float32)
        p0 = dvec * 0.09
        p1 = dvec * rng.uniform(0.82, 0.96)
        ts = np.linspace(0.0, 1.0, 7)[:, None]
        seg_pts = (1.0 - ts) * p0 + ts * p1
        # Add slight organic curve to spokes
        perp = rng.normal(0.0, 0.015, (7, 3)).astype(np.float32)
        perp[0] = 0.0
        seg_pts += perp * np.sin(ts * math.pi)
        line_s_list.append(seg_pts[:-1])
        line_e_list.append(seg_pts[1:])
        line_layer_list.append(np.full(6, LAYER_SPOKE, dtype=np.uint8))
        line_alpha_list.append((np.linspace(0.80, 0.26, 6) * bright).astype(np.float32))

        n_bp = 32
        bt = rng.uniform(0.10, 0.96, n_bp)[:, None]
        b_pts = (1.0 - bt) * p0 + bt * p1 + rng.normal(0.0, 0.016, (n_bp, 3)).astype(np.float32)
        spoke_pts.append(b_pts)
        spoke_alp.append(rng.uniform(0.55, 1.10, n_bp) * bright)
        spoke_ht.append(np.clip(0.85 - 0.38 * bt[:, 0], 0.25, 1.0))

    add_points(np.vstack(spoke_pts), LAYER_SPOKE, np.concatenate(spoke_alp), np.concatenate(spoke_ht))

    # 4. Curved internal holographic filaments (~90 organic tendrils)
    fil_pts, fil_alp, fil_ht = [], [], []
    for _ in range(90):
        u0 = rng.normal(0.0, 1.0, 3)
        u0 /= np.linalg.norm(u0) + 1e-6
        r0 = rng.uniform(0.12, 0.38)
        u1 = u0 + rng.normal(0.0, 0.72, 3)
        u1 /= np.linalg.norm(u1) + 1e-6
        r1 = rng.uniform(0.68, 0.98)
        ctrl = (u0 * r0 + u1 * r1) * 0.56 + rng.normal(0.0, 0.18, 3)

        steps = 11
        t = np.linspace(0.0, 1.0, steps)[:, None]
        curve = (((1 - t) ** 2) * (u0 * r0) + 2 * (1 - t) * t * ctrl + (t ** 2) * (u1 * r1)).astype(np.float32)
        line_s_list.append(curve[:-1])
        line_e_list.append(curve[1:])
        line_layer_list.append(np.full(steps - 1, LAYER_FILAMENT, dtype=np.uint8))
        line_alpha_list.append(rng.uniform(0.24, 0.58, steps - 1).astype(np.float32))

        n_fn = 12
        ft = rng.uniform(0.0, 1.0, n_fn)[:, None]
        fpts = ((1 - ft) ** 2) * (u0 * r0) + 2 * (1 - ft) * ft * ctrl + (ft ** 2) * (u1 * r1)
        fpts += rng.normal(0.0, 0.010, (n_fn, 3))
        fil_pts.append(fpts)
        fil_alp.append(rng.uniform(0.50, 1.05, n_fn))
        fil_ht.append(rng.uniform(0.40, 0.85, n_fn))

    add_points(np.vstack(fil_pts), LAYER_FILAMENT, np.concatenate(fil_alp), np.concatenate(fil_ht))

    # 5. Dense irregular outer spherical shell & molten-gold surface clusters (~2400 pts)
    n_shell = 2400
    n_anchors = 52
    anchors = rng.normal(0.0, 1.0, (n_anchors, 3))
    anchors /= np.linalg.norm(anchors, axis=1, keepdims=True) + 1e-6
    chosen = rng.integers(0, n_anchors, n_shell)
    dirs = anchors[chosen] + rng.normal(0.0, 0.22, (n_shell, 3))
    dirs /= np.linalg.norm(dirs, axis=1, keepdims=True) + 1e-6
    radii = rng.uniform(0.85, 1.01, n_shell)[:, None]
    pts_shell = dirs * radii
    add_points(pts_shell, LAYER_SHELL, rng.uniform(0.58, 1.32, n_shell), rng.uniform(0.28, 0.82, n_shell))

    positions = np.vstack(pos_list)
    layers = np.concatenate(layer_list)
    base_alpha = np.concatenate(alpha_list)
    heat = np.concatenate(heat_list)
    radial_dist = np.linalg.norm(positions, axis=1).astype(np.float32)
    phase = rng.uniform(0.0, 2.0 * math.pi, len(positions)).astype(np.float32)

    return HologramDataset(
        positions=positions,
        layers=layers,
        base_alpha=base_alpha,
        heat=heat,
        phase=phase,
        radial_dist=radial_dist,
        line_starts=np.vstack(line_s_list).astype(np.float32),
        line_ends=np.vstack(line_e_list).astype(np.float32),
        line_layers=np.concatenate(line_layer_list),
        line_alpha=np.concatenate(line_alpha_list),
    )


class HoloEntityItem(QQuickPaintedItem):
    """Golden holographic sphere using internal float32 HDR-style compositing into 8-bit SDR RGBA8888."""

    stateLabelChanged = Signal()

    def __init__(self, parent: QQuickPaintedItem | None = None) -> None:
        super().__init__(parent)
        self.setOpaquePainting(False)
        self.setAntialiasing(True)

        self._dataset = build_reference_hologram()
        self._controller = AnimationController()
        self._active_rendering = True
        self._destroyed = False
        self._target_fps = 28
        self._state_label = AssistantState.IDLE.value
        self._sub_label = SubActivity.NONE.value

        self._base_angle = 0.0
        self._orbit_angles = np.zeros(4, dtype=np.float32)
        self._last_tick = time.perf_counter()
        self._fps_callback: Callable[[], None] | None = None

        self._res = 260
        self._rgba = np.zeros((self._res, self._res, 4), dtype=np.uint8)
        self._precompute_corona_maps()

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(26)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()
        self.destroyed.connect(self._on_destroyed)

    def _on_destroyed(self, *_args: object) -> None:
        self._destroyed = True
        self._active_rendering = False
        self._fps_callback = None
        try:
            self._timer.stop()
        except Exception:
            pass

    def stop_rendering(self) -> None:
        self._destroyed = True
        self._active_rendering = False
        self._fps_callback = None
        try:
            self._timer.stop()
        except Exception:
            pass

    def _precompute_corona_maps(self) -> None:
        n = self._res
        half = n * 0.5
        radius = n * 0.43
        yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
        rr = np.sqrt((xx - half) ** 2 + (yy - half) ** 2) / radius
        pupil_mask = np.clip((rr - 0.042) / 0.040, 0.08, 1.0)
        torus_ring = np.exp(-((rr - 0.086) ** 2) / 0.00072) * 1.05
        inner_halo = np.exp(-rr / 0.19) * 0.44 * pupil_mask
        # Crisp inner eye halo without outer uniform fog ring on bright desktop backgrounds
        outer_rim = np.exp(-((rr - 0.94) ** 2) / 0.0040) * 0.025
        edge_fade = np.clip((1.03 - rr) / 0.12, 0.0, 1.0)
        self._corona_map = (torus_ring + inner_halo + outer_rim).astype(np.float32)
        self._corona_heat_map = np.clip(torus_ring * 0.92 + inner_halo * 0.68, 0.0, 1.25).astype(np.float32)
        # Authentic dark central aperture contrast inside the molten eye ring (transparent everywhere outside sphere)
        self._pupil_shadow = (np.exp(-(rr ** 2) / 0.0048) * 0.85 * np.clip((0.10 - rr) / 0.035, 0.0, 1.0)).astype(np.float32)
        self._core_depth_tint = (np.exp(-(rr ** 2) / 0.055) * 0.16 * edge_fade).astype(np.float32)

    def bind_frame_callback(self, callback: Callable[[], None]) -> None:
        self._fps_callback = callback

    @Property(bool, notify=stateLabelChanged)
    def renderingActive(self) -> bool:
        return self._active_rendering

    @renderingActive.setter
    def renderingActive(self, value: bool) -> None:
        if self._active_rendering == bool(value):
            return
        self._active_rendering = bool(value)
        if self._active_rendering:
            self._last_tick = time.perf_counter()
            self._timer.start()
            self.update()
        else:
            self._timer.stop()
        self.stateLabelChanged.emit()

    @Property(str, notify=stateLabelChanged)
    def assistantState(self) -> str:
        return self._state_label

    @Slot(str, str)
    def applyState(self, state_name: str, sub_activity_name: str = "NONE") -> None:
        try:
            st = AssistantState(state_name)
        except ValueError:
            st = AssistantState.IDLE
        try:
            sub = SubActivity(sub_activity_name)
        except ValueError:
            sub = SubActivity.NONE
        self._state_label = st.value
        self._sub_label = sub.value
        self._controller.set_state(st, sub)
        self.stateLabelChanged.emit()
        if self._active_rendering:
            self.update()

    @Slot(float)
    def setAudioEnergy(self, level: float) -> None:
        self._controller.set_audio_energy(level)

    @Slot(float)
    def setTtsAmplitude(self, level: float) -> None:
        self._controller.set_tts_amplitude(level)

    def _on_tick(self) -> None:
        if self._destroyed or not self._active_rendering or not self.isVisible():
            return
        now = time.perf_counter()
        dt = now - self._last_tick
        self._last_tick = now

        params = self._controller.step(dt)
        self._base_angle += params.rotation_speed * dt
        self._orbit_angles += dt * params.orbital_speed_mult * np.array([0.14, -0.11, 0.19, -0.24], dtype=np.float32)
        self.update()

    def _transform_points(self, pts: np.ndarray, layers: np.ndarray, p: HoloVisualParams) -> np.ndarray:
        out = pts.copy()
        for idx, lid in enumerate((LAYER_ORBIT_EQUATOR, LAYER_ORBIT_MERIDIAN, LAYER_ORBIT_MID, LAYER_ORBIT_INNER)):
            mask = layers == lid
            if np.any(mask):
                ang = float(self._orbit_angles[idx]) * (1.0 - 0.55 * p.ring_alignment)
                wobble = 0.09 * math.sin(ang * 1.25 + idx * 1.4) * (1.0 - 0.7 * p.ring_alignment)
                ca, sa = math.cos(ang), math.sin(ang)
                cw, sw = math.cos(wobble), math.sin(wobble)
                axis_rot = np.array([[ca, -sa, 0.0], [sa, ca, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
                wob_rot = np.array([[1.0, 0.0, 0.0], [0.0, cw, -sw], [0.0, sw, cw]], dtype=np.float32)
                out[mask] = (out[mask] @ axis_rot.T) @ wob_rot.T

        tilt_x = 0.24 + 0.08 * math.sin(self._base_angle * 0.65)
        tilt_y = self._base_angle
        tilt_z = -0.10 + 0.06 * math.cos(self._base_angle * 0.45)
        rot = _rot_matrix(tilt_x, tilt_y, tilt_z)
        return out @ rot.T

    def _render_hdr_image(self, p: HoloVisualParams) -> QImage:
        ds = self._dataset
        n = self._res
        n_pix = n * n
        cx = cy = n * 0.5
        radius = n * 0.43

        breath = 1.0 + 0.065 * math.sin(p.breath_phase)
        glow = p.core_glow * breath * (1.0 - 0.58 * p.muted_dim)

        # 1. Rotate & project 3D particle structure
        rot_pts = self._transform_points(ds.positions, ds.layers, p)
        radial_mod = np.ones(len(rot_pts), dtype=np.float32)
        if p.radial_wave > 0.01:
            radial_mod += 0.055 * p.radial_wave * np.sin(ds.radial_dist * 10.0 - p.pulse_phase * 2.0 * math.pi + ds.phase)
        if p.inward_flow > 0.01:
            flow_off = (ds.phase / (2.0 * math.pi) + p.pulse_phase) % 1.0
            radial_mod -= 0.085 * p.inward_flow * flow_off * (ds.layers == LAYER_FILAMENT)
        if p.outward_pulse > 0.01:
            crest = np.exp(-((ds.radial_dist - p.pulse_phase) ** 2) / 0.018)
            radial_mod += 0.055 * p.outward_pulse * crest
        rot_pts *= radial_mod[:, None]

        cam_dist = 3.1
        z_norm = rot_pts[:, 2]
        persp = cam_dist / (cam_dist - z_norm * 0.72)
        px = np.rint(cx + rot_pts[:, 0] * radius * persp).astype(np.int32)
        py = np.rint(cy - rot_pts[:, 1] * radius * persp).astype(np.int32)

        depth_cue = np.clip((z_norm + 1.08) / 2.05, 0.24, 1.05)
        shimmer = 0.90 + 0.14 * np.sin(ds.phase * 2.0 + p.breath_phase * 2.1)
        intensity = ds.base_alpha * shimmer * depth_cue * p.shell_brightness * (1.0 - 0.54 * p.muted_dim)
        intensity[ds.layers == LAYER_CORE] *= 0.72 + 0.42 * p.core_glow

        if p.scan_intensity > 0.01:
            scan_y = (p.scan_phase - 1.0) * 1.05
            scan_band = np.exp(-((rot_pts[:, 1] - scan_y) ** 2) / 0.016)
            intensity += 0.95 * p.scan_intensity * scan_band
        if p.ring_sequence > 0.01:
            active_orbit = int((p.pulse_phase * 4.0) % 4) + LAYER_ORBIT_EQUATOR
            intensity += 0.65 * p.ring_sequence * (ds.layers == active_orbit)
        if p.outward_pulse > 0.01:
            crest = np.exp(-((ds.radial_dist - p.pulse_phase * 1.05) ** 2) / 0.022)
            intensity += 0.68 * p.outward_pulse * crest
        if p.transfer_stream > 0.01:
            stream_band = np.exp(-((ds.radial_dist - (1.0 - p.pulse_phase)) ** 2) / 0.025)
            intensity += 0.72 * p.transfer_stream * stream_band

        valid = (px >= 1) & (px < n - 1) & (py >= 1) & (py < n - 1)
        center_idx = py[valid] * n + px[valid]
        vi = intensity[valid] * 0.88
        vh = (vi * ds.heat[valid]).astype(np.float32)

        # Fast C-loop bincount 5-tap Gaussian splat (~5x faster than np.add.at)
        acc_i = self._corona_map.ravel() * (glow * 0.82)
        acc_h = self._corona_heat_map.ravel() * (glow * 0.82)

        for off, w in ((0, 0.60), (-1, 0.10), (1, 0.10), (-n, 0.10), (n, 0.10)):
            idx = center_idx + off
            acc_i += np.bincount(idx, weights=vi * w, minlength=n_pix)
            acc_h += np.bincount(idx, weights=vh * w, minlength=n_pix)

        hdr = acc_i.reshape(n, n)
        heat_buf = acc_h.reshape(n, n)

        # 2. Filmic molten-gold tone mapping with crisp opacity over light & dark desktops
        hdr_clean = np.maximum(0.0, hdr - 0.015)
        lum = 1.0 - np.exp(-hdr_clean * 1.68)
        hot = np.clip(heat_buf * 1.15 + np.maximum(0.0, hdr_clean - 0.85) * 0.55, 0.0, 1.0)
        part_alpha = 1.0 - np.exp(-hdr_clean * 2.55)

        dark_occ = np.clip(self._pupil_shadow * (1.0 - 0.35 * p.muted_dim) + self._core_depth_tint * 0.45, 0.0, 0.86)
        final_alpha = np.clip(np.maximum(part_alpha, dark_occ * 0.92), 0.0, 1.0)
        glow_share = np.where(final_alpha > 1e-4, np.clip(lum / np.maximum(final_alpha, 1e-4), 0.0, 1.0), 0.0)

        warn = p.warning_mix
        straight_r = 214.0 + 41.0 * hot
        straight_g = (122.0 + 114.0 * hot) * (1.0 - 0.36 * warn)
        straight_b = (12.0 + 150.0 * (hot ** 1.65)) * (1.0 - 0.55 * warn)
        # Blend obsidian-amber pupil shadow cleanly behind bright molten particles inside core eye
        mix_r = straight_r * glow_share + 18.0 * (1.0 - glow_share)
        mix_g = straight_g * glow_share + 10.0 * (1.0 - glow_share)
        mix_b = straight_b * glow_share + 2.0 * (1.0 - glow_share)

        a_col = np.clip(final_alpha * 255.0, 0.0, 255.0)
        r_col = np.clip(mix_r * final_alpha, 0.0, a_col)
        g_col = np.clip(mix_g * final_alpha, 0.0, a_col)
        b_col = np.clip(mix_b * final_alpha, 0.0, a_col)

        self._rgba[:, :, 0] = r_col.astype(np.uint8)
        self._rgba[:, :, 1] = g_col.astype(np.uint8)
        self._rgba[:, :, 2] = b_col.astype(np.uint8)
        self._rgba[:, :, 3] = a_col.astype(np.uint8)

        img = QImage(self._rgba.data, n, n, n * 4, QImage.Format_RGBA8888_Premultiplied)

        # 3. Anti-aliased additive orbital rims, radial shafts & curved filaments
        p_img = QPainter(img)
        p_img.setRenderHint(QPainter.Antialiasing, True)
        p_img.setCompositionMode(QPainter.CompositionMode_Plus)

        ls = self._transform_points(ds.line_starts, ds.line_layers, p)
        le = self._transform_points(ds.line_ends, ds.line_layers, p)
        ps = cam_dist / (cam_dist - ls[:, 2] * 0.72)
        pe = cam_dist / (cam_dist - le[:, 2] * 0.72)
        lsx, lsy = cx + ls[:, 0] * radius * ps, cy - ls[:, 1] * radius * ps
        lex, ley = cx + le[:, 0] * radius * pe, cy - le[:, 1] * radius * pe

        l_depth = np.clip((0.5 * (ls[:, 2] + le[:, 2]) + 1.05) / 2.05, 0.20, 1.0)
        l_int = ds.line_alpha * l_depth * p.filament_energy * (1.0 - 0.54 * p.muted_dim)
        if p.outward_pulse > 0.01:
            l_rad = np.linalg.norm(0.5 * (ds.line_starts + ds.line_ends), axis=1)
            l_int += 0.45 * p.outward_pulse * np.exp(-((l_rad - p.pulse_phase) ** 2) / 0.03)
        l_int = np.clip(l_int, 0.0, 1.0)

        is_spoke = ds.line_layers == LAYER_SPOKE
        is_orbit = (ds.line_layers >= LAYER_ORBIT_EQUATOR) & (ds.line_layers <= LAYER_ORBIT_INNER)
        buckets = [
            (is_orbit & (l_int >= 0.30), 1.45, QColor(255, 206, 84, 118)),
            (is_orbit & (l_int < 0.30), 1.0, QColor(218, 134, 24, 62)),
            (is_spoke & (l_int >= 0.40), 1.35, QColor(255, 218, 114, 115)),
            (is_spoke & (l_int < 0.40), 0.95, QColor(225, 152, 36, 62)),
            ((~is_spoke) & (~is_orbit) & (l_int >= 0.32), 0.95, QColor(246, 178, 52, 86)),
            ((~is_spoke) & (~is_orbit) & (l_int < 0.32), 0.75, QColor(188, 102, 16, 48)),
        ]
        for mask, width, col in buckets:
            if not np.any(mask):
                continue
            if warn > 0.05:
                col = QColor(
                    col.red(),
                    int(col.green() * (1.0 - 0.35 * warn)),
                    int(col.blue() * (1.0 - 0.50 * warn)),
                    col.alpha(),
                )
            p_img.setPen(QPen(col, width))
            idxs = np.flatnonzero(mask)
            lines = [QLineF(float(lsx[i]), float(lsy[i]), float(lex[i]), float(ley[i])) for i in idxs]
            p_img.drawLines(lines)

        # Curved 3D elliptical latitude verification scan ring
        if p.scan_intensity > 0.05:
            y_lat = (p.scan_phase - 1.0) * 0.95
            r_lat = math.sqrt(max(0.0, 1.0 - y_lat ** 2))
            if r_lat > 0.08:
                ang_s = np.linspace(0.0, 2.0 * math.pi, 65)
                ring_3d = np.column_stack([
                    r_lat * np.cos(ang_s),
                    np.full(65, y_lat),
                    r_lat * np.sin(ang_s),
                ]).astype(np.float32)
                ring_p = cam_dist / (cam_dist - ring_3d[:, 2] * 0.72)
                rx_px = cx + ring_3d[:, 0] * radius * ring_p
                ry_px = cy - ring_3d[:, 1] * radius * ring_p
                front = ring_3d[:, 2] >= -0.15
                scan_pen = QPen(QColor(255, 236, 158, int(155 * p.scan_intensity)), 1.7)
                p_img.setPen(scan_pen)
                scan_lines = [
                    QLineF(float(rx_px[i]), float(ry_px[i]), float(rx_px[i + 1]), float(ry_px[i + 1]))
                    for i in range(64)
                    if front[i] or front[i + 1]
                ]
                p_img.drawLines(scan_lines)

        p_img.end()
        return img

    def paint(self, painter: QPainter) -> None:
        if self._destroyed:
            return
        w = float(self.width())
        h = float(self.height())
        if w <= 4.0 or h <= 4.0:
            return

        if self._fps_callback is not None:
            self._fps_callback()

        params = self._controller.snapshot_params()
        img = self._render_hdr_image(params)

        side = min(w, h)
        target = QRectF((w - side) * 0.5, (h - side) * 0.5, side, side)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(target, img)
