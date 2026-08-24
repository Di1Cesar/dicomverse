from __future__ import annotations

import numpy as np
import pytest

from pipeline import dicom_to_mesh


def _sphere_volume(size: int, radius: float) -> dicom_to_mesh.Volume:
    zz, yy, xx = np.mgrid[0:size, 0:size, 0:size]
    center = (size - 1) / 2
    dist = np.sqrt((zz - center) ** 2 + (yy - center) ** 2 + (xx - center) ** 2)
    data = (radius - dist).astype(np.float32)  # positivo dentro da esfera, negativo fora
    return dicom_to_mesh.Volume(data=data, spacing=(1.0, 1.0, 1.0))


def _plane_cut_volume(size: int) -> dicom_to_mesh.Volume:
    """Um volume que cruza o nível 0 num plano que toca as bordas X/Y — a
    isosuperfície resultante fica aberta (não watertight), simulando uma
    estrutura que sai do campo de visão do exame."""
    z_idx = np.arange(size).reshape(size, 1, 1) - (size / 2)
    data = np.broadcast_to(z_idx, (size, size, size)).astype(np.float32).copy()
    return dicom_to_mesh.Volume(data=data, spacing=(1.0, 1.0, 1.0))


def test_build_mesh_from_series_reports_volume_for_watertight_mesh(tmp_path, monkeypatch):
    size, radius = 24, 8.0
    monkeypatch.setattr(dicom_to_mesh, "load_dicom_volume", lambda *a, **k: _sphere_volume(size, radius))

    report = dicom_to_mesh.build_mesh_from_series(
        input_dir=tmp_path,  # não é lido de verdade: load_dicom_volume está mockado acima
        output_path=tmp_path / "sphere.glb",
        level=0.0,
        smooth_iterations=0,
        decimate_faces=None,
        min_component_faces=0,
    )

    assert report["watertight"] is True
    assert report["volume_mm3"] is not None
    assert report["volume_cm3"] == pytest.approx(report["volume_mm3"] / 1000.0)

    expected_mm3 = (4 / 3) * np.pi * radius**3
    assert report["volume_cm3"] == pytest.approx(expected_mm3 / 1000.0, rel=0.15)
    assert (tmp_path / "sphere.glb").exists()


def test_build_mesh_from_series_omits_volume_for_open_mesh(tmp_path, monkeypatch):
    monkeypatch.setattr(dicom_to_mesh, "load_dicom_volume", lambda *a, **k: _plane_cut_volume(10))

    report = dicom_to_mesh.build_mesh_from_series(
        input_dir=tmp_path,
        output_path=tmp_path / "clipped.glb",
        level=0.0,
        smooth_iterations=0,
        decimate_faces=None,
        min_component_faces=0,
    )

    assert report["watertight"] is False
    assert report["volume_mm3"] is None
    assert report["volume_cm3"] is None
