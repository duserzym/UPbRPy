"""Portable labels over real reduction stages driven only by synthetic counts."""
from dataclasses import replace
from itertools import product

import numpy as np
import pandas as pd
import pytest

from GUI.workflows import WORKFLOW_PRESETS
from UPbRPy.export_labels import export_uncertainty_frame, restore_uncertainty_names
from UPbRPy.pipeline import FitSettings, PipelineConfig, PipelineStage, ReductionPipeline
from UPbRPy.reproducibility import export_reduction_bundle
from UPbRPy.results import ReductionDecision, build_publication_tables
from UPbRPy.standards import standard_archive
from UPbRPy.uncertainty import UncertaintySettings


SYSTEMATICS = tuple(product((False, True), (False, True), ("none", "user", "secondary"), (False, True)))


def synthetic_workflow_pipeline(key):
    """Use preset materials, standards and calibration on invented cps traces."""
    preset = WORKFLOW_PRESETS[key]
    samples = tuple(dict.fromkeys((preset.primary_standard, preset.pb_ratio_standard,
        preset.th_ratio_standard, *preset.secondary_standards, *preset.concentration_standards, "Unknown")))
    archive = standard_archive.copy()
    for sample in samples[:-1]:
        if sample not in archive.index:
            # Some preset labels (TR1) need a user library in production.
            # Give them an explicit reference composition for this synthetic run.
            archive.loc[sample] = archive.loc["S513"]
    channels = ("29Si", "44Ca", "49Ti", "202Hg", "204Hg", "206Pb", "207Pb", "208Pb", "232Th", "238U")
    windows, records = [], []
    for i, sample in enumerate(samples * 3):
        name, start = f"{sample}_{i}", i * 20.
        windows.append(dict(spot_names=name, sample=sample, spot_starting_times=start,
            baseline_start_times=start, baseline_end_times=start + 2,
            plateau_start_times=start + 3, plateau_end_times=start + 10,
            signal_start_times=start + 3, signal_end_times=start + 11))
        if sample == "Unknown":
            r68, r76, r82 = .08 / .85, .056 * .85 + .84 * .15, .025 + .08 / .85 * .15 / (.8 * .47)
        else:
            ref = archive.loc[sample]
            r68, r76, r82 = (float(ref[c]) for c in
                ("206Pb/238U*", "207Pb/206Pb*", "208Pb/232Th*"))
            if sample == preset.primary_standard and preset.common_pb_calibration == "tera_wasserburg":
                r68 /= .85
                r76 = .85 * r76 + .15 * float(ref["207Pb/206Pb_i"])
        pb206, th232, u238 = 10000. * r68, 8000., 10000.
        signal = (10000., 12000., 8000., 10., 2.3 + .15 * pb206 / 18.,
                  pb206, r76 * pb206, r82 * th232, th232, u238)
        for j in range(12):
            # Smooth, nonconstant isotope signals keep fit and uncertainty
            # branches populated without reading any analytical measurements.
            scale = (1 + .002 * i) * (1 + .004 * j)
            row = dict(spot_name=name, sample=sample, Time=start + j)
            row.update({c: 2. + (.1 * j if j < 3 else s * scale)
                        for c, s in zip(channels, signal)})
            records.append(row)
    config = PipelineConfig(workflow_key=key, material=preset.internal_material,
        primary_channel=preset.primary_channel,
        primary_68_standard=preset.primary_standard,
        primary_76_standard=preset.pb_ratio_standard,
        primary_82_standard=preset.th_ratio_standard,
        secondary_standards=preset.secondary_standards,
        concentration_standards=preset.concentration_standards,
        common_pb_calibration=preset.common_pb_calibration,
        downhole=FitSettings(method="mean"), session=FitSettings(method="mean"))
    return ReductionPipeline(pd.DataFrame(windows), pd.DataFrame(records), channels,
        archive, config, build_diagnostic_plots=False)


def sweep_frames(pipeline, method, depth, calibration_fit=False):
    """Yield every written spot/depth frame for the systematic switch product."""
    for decay, u_ratio, long_term, session in SYSTEMATICS:
        settings = UncertaintySettings(propagate_calibration_fit=calibration_fit,
            propagate_decay_constants=decay,
            propagate_u238_u235=u_ratio, long_term_reproducibility_mode=long_term,
            long_term_reproducibility_relative_1s=.001)
        pipeline.update_config(replace(pipeline.config, uncertainty=settings,
            decision=ReductionDecision(common_pb_method=method,
                include_calibration_uncertainty=session)), invalidate_from=PipelineStage.FINALIZE)
        # Depth is cached independently of FINALIZE; exercise every budget.
        pipeline.cache.invalidate(PipelineStage.DEPTH_PROFILE)
        finalized = pipeline.run_finalize()
        profile = pipeline.run_depth_profile() if depth else None
        if profile is not None:
            assert profile.attrs["uncertainty_settings"] == settings.to_dict()
        yield "spot", pipeline.run_spot_means()
        tables = build_publication_tables(finalized, depth_profile=profile)
        for name, frame in tables.items():
            yield "depth" if name == "Depth profiles" else "spot", frame
        if profile is not None:
            yield "depth", profile


@pytest.mark.parametrize("key", WORKFLOW_PRESETS)
@pytest.mark.parametrize("method", ("none", "204", "207", "208"))
@pytest.mark.parametrize("depth", (False, True))
@pytest.mark.parametrize("calibration_fit", (False, True), ids=("fit_off", "fit_on"))
def test_workflow_export_label_sweep(key, method, depth, calibration_fit):
    pipeline = synthetic_workflow_pipeline(key)
    pipeline.update_config(replace(pipeline.config,
        uncertainty=UncertaintySettings(propagate_calibration_fit=calibration_fit)),
        invalidate_from=PipelineStage.SESSION)
    for context, frame in sweep_frames(pipeline, method, depth, calibration_fit):
        exported = export_uncertainty_frame(frame, context=context)
        assert exported.columns.is_unique
        if calibration_fit and any("_2e_with_calibration" in c for c in frame):
            assert any("incl_session_downhole" in c or "incl. session + downhole" in c for c in exported)
        restored = restore_uncertainty_names(exported, context=context)
        pd.testing.assert_frame_equal(restored, frame, check_exact=True)
        pd.testing.assert_frame_equal(export_uncertainty_frame(exported, context=context), exported)


def test_apatite_common_pb_depth_bundle(tmp_path):
    pipeline = synthetic_workflow_pipeline("apatite")
    pipeline.update_config(replace(pipeline.config,
        decision=ReductionDecision(common_pb_method="208")), invalidate_from=PipelineStage.FINALIZE)
    depth = pipeline.run_depth_profile()
    for method in ("204Pb_corrected_206Pb/238U", "206Pb/238U_207Pb_corrected", "206Pb/238U_208Pb_corrected"):
        assert method + "_2e_no_calibration" in depth
        assert np.isfinite(depth[method]).any()
    bundle = export_reduction_bundle(pipeline, tmp_path / "export")
    assert not bundle.warnings
    for relative in ("spot_mean_results.csv", "depth_profile_results.csv",
                     "UPbRPy_publication_results/parallel_audit.csv",
                     "UPbRPy_publication_results/depth_profiles.csv"):
        path = bundle.directory / relative
        assert path in bundle.files
        assert path.is_file()
