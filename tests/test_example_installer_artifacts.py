from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
from pathlib import Path

from uhome_server.config import get_repo_root
from uhome_server.installer.bundle import (
    BUNDLE_SCHEMA_VERSION,
    SYNTHETIC_LICENCE,
    SYNTHETIC_PROVENANCE,
    UHOMEBundleComponent,
    UHOMEBundleManifest,
    UHOMEHostProfileRef,
    read_bundle_manifest,
    verify_bundle,
)
from uhome_server.installer.executor import execute_staged_install
from uhome_server.installer.plan import build_uhome_install_plan
from uhome_server.installer.promotion import promote_target_root, rollback_promoted_target
from uhome_server.installer.staging import stage_install_artifacts


def test_example_standalone_bundle_verifies():
    bundle_dir = get_repo_root() / "examples" / "installer" / "bundles" / "standalone"
    manifest = read_bundle_manifest(bundle_dir)
    assert manifest is not None
    result = verify_bundle(manifest, bundle_dir)
    assert result.valid is True
    assert manifest.host_profile is not None
    assert manifest.host_profile.profile_id == "standalone-linux"


def test_example_dual_boot_bundle_verifies():
    bundle_dir = get_repo_root() / "examples" / "installer" / "bundles" / "dual-boot"
    manifest = read_bundle_manifest(bundle_dir)
    assert manifest is not None
    result = verify_bundle(manifest, bundle_dir)
    assert result.valid is True
    assert manifest.host_profile is not None
    assert manifest.host_profile.profile_id == "dual-boot-steam-node"


def test_example_dual_boot_bundle_builds_dual_boot_plan():
    repo_root = get_repo_root()
    bundle_dir = repo_root / "examples" / "installer" / "bundles" / "dual-boot"
    probe_path = repo_root / "examples" / "installer" / "probes" / "dual-boot-steam-node.json"
    plan = build_uhome_install_plan(bundle_dir, json.loads(probe_path.read_text(encoding="utf-8")))
    assert plan.ready is True
    assert plan.host_profile_id == "dual-boot-steam-node"
    assert any(step.action == "enable_steam_console_mode" for step in plan.steps)


def test_example_standalone_flow_records_reinstall_context(tmp_path):
    repo_root = get_repo_root()
    bundle_dir = repo_root / "examples" / "installer" / "bundles" / "standalone"
    probe = json.loads(
        (repo_root / "examples" / "installer" / "probes" / "standalone-linux.json").read_text(
            encoding="utf-8"
        )
    )
    stage_dir = tmp_path / "stage"
    target_root = tmp_path / "target"
    host_root = tmp_path / "host"

    plan, staged = stage_install_artifacts(bundle_dir, stage_dir, probe)
    assert plan.ready is True
    receipt = json.loads(staged.receipt_path.read_text(encoding="utf-8"))
    assert receipt["storage_identity_evidence"]["complete"] is True

    execute_staged_install(stage_dir, target_root)
    first = promote_target_root(target_root, host_root)
    first_receipt = json.loads(first.receipt_path.read_text(encoding="utf-8"))
    assert first_receipt["reinstall_context"]["current_host_profile_id"] == "standalone-linux"
    assert first_receipt["reinstall_context"]["rollback_supported"] is True
    assert first_receipt["reinstall_context"]["storage_identity_complete"] is True

    second = promote_target_root(target_root, host_root)
    second_receipt = json.loads(second.receipt_path.read_text(encoding="utf-8"))
    assert second_receipt["reinstall_context"]["same_bundle_id"] is True
    assert second_receipt["reinstall_context"]["same_host_profile_id"] is True

    rollback = rollback_promoted_target(host_root)
    assert rollback.state_path.exists()


def test_example_dual_boot_flow_records_profile_evidence(tmp_path):
    repo_root = get_repo_root()
    bundle_dir = repo_root / "examples" / "installer" / "bundles" / "dual-boot"
    probe = json.loads(
        (repo_root / "examples" / "installer" / "probes" / "dual-boot-steam-node.json").read_text(
            encoding="utf-8"
        )
    )
    stage_dir = tmp_path / "stage"
    plan, staged = stage_install_artifacts(bundle_dir, stage_dir, probe)
    assert plan.ready is True
    assert plan.host_profile_id == "dual-boot-steam-node"
    receipt = json.loads(staged.receipt_path.read_text(encoding="utf-8"))
    assert receipt["host_profile"]["boot_mode"] == "dual-boot"
    assert (
        receipt["preflight"]["capability_checks"]["dual_boot_disk_layout_present"]["passed"] is True
    )
    assert receipt["storage_identity_evidence"]["windows_disk_id"] == "disk-windows-root-002"


def test_example_standalone_installs_from_a_copied_bundle(tmp_path):
    """A bundle copied out of the repo — a Depot-shaped path — installs standalone."""
    repo_root = get_repo_root()
    source = repo_root / "examples" / "installer" / "bundles" / "standalone"
    copy_dir = tmp_path / "depot" / "bundles" / "standalone"
    shutil.copytree(source, copy_dir)

    manifest = read_bundle_manifest(copy_dir)
    assert manifest is not None
    assert verify_bundle(manifest, copy_dir).valid is True

    probe = json.loads(
        (repo_root / "examples" / "installer" / "probes" / "standalone-linux.json").read_text(
            encoding="utf-8"
        )
    )
    plan, _staged = stage_install_artifacts(copy_dir, tmp_path / "stage", probe)
    assert plan.ready is True

    execution = execute_staged_install(tmp_path / "stage", tmp_path / "target")
    assert set(execution.installed_components) == {
        "jellyfin",
        "comskip",
        "hdhomerun_config",
        "udos_uhome",
    }

    promotion = promote_target_root(tmp_path / "target", tmp_path / "host")
    receipt = json.loads(promotion.receipt_path.read_text(encoding="utf-8"))
    assert receipt["reinstall_context"]["current_host_profile_id"] == "standalone-linux"
    assert receipt["reinstall_context"]["rollback_supported"] is True


def test_copied_bundle_with_a_tampered_component_is_rejected(tmp_path):
    repo_root = get_repo_root()
    source = repo_root / "examples" / "installer" / "bundles" / "standalone"
    copy_dir = tmp_path / "depot" / "bundles" / "standalone"
    shutil.copytree(source, copy_dir)
    payload = copy_dir / "components" / "comskip" / "payload.tar.gz"
    payload.write_bytes(payload.read_bytes() + b"tampered")

    manifest = read_bundle_manifest(copy_dir)
    assert manifest is not None
    result = verify_bundle(manifest, copy_dir)
    assert result.valid is False
    assert result.corrupt == ["comskip"]

# ── Synthetic fixtures vs. distributable artifacts (P2-1) ───────────────────


def _example_bundle_dirs():
    root = get_repo_root() / "examples" / "installer" / "bundles"
    return sorted(path for path in root.iterdir() if (path / "uhome-bundle.json").is_file())


def test_example_bundles_declare_themselves_synthetic():
    for bundle_dir in _example_bundle_dirs():
        manifest = read_bundle_manifest(bundle_dir)
        assert manifest is not None, bundle_dir
        assert manifest.synthetic is True, f"{bundle_dir.name} must declare synthetic: true"
        for component in manifest.components:
            assert component.provenance == SYNTHETIC_PROVENANCE
            assert component.licence == SYNTHETIC_LICENCE
            assert component.source_url == ""


def test_example_payloads_are_readme_stubs():
    """Every example payload is a one-file README stub, not a binary."""
    for bundle_dir in _example_bundle_dirs():
        manifest = read_bundle_manifest(bundle_dir)
        assert manifest is not None
        for component in manifest.components:
            payload = bundle_dir / component.artifact_path
            with tarfile.open(payload, "r:gz") as archive:
                members = archive.getmembers()
                assert [member.name for member in members] == ["README.txt"]
                assert members[0].size < 1024
                text = archive.extractfile(members[0]).read().decode("utf-8")
            assert "SYNTHETIC FIXTURE" in text
            assert "NOT a distributable artifact" in text


def test_synthetic_examples_verify_as_fixtures_but_never_as_distributable():
    for bundle_dir in _example_bundle_dirs():
        manifest = read_bundle_manifest(bundle_dir)
        assert manifest is not None

        as_fixture = verify_bundle(manifest, bundle_dir)
        assert as_fixture.valid is True
        assert as_fixture.distributable_gaps == []

        as_release = verify_bundle(manifest, bundle_dir, require_distributable=True)
        assert as_release.valid is False
        assert any("synthetic" in gap for gap in as_release.distributable_gaps)


def _manifest_with_component(tmp_path, **component_overrides):
    payload = tmp_path / "components" / "jellyfin" / "payload.tar.gz"
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(b"payload")
    fields = {
        "component_id": "jellyfin",
        "display_name": "Jellyfin",
        "version": "10.9.0",
        "artifact_path": "components/jellyfin/payload.tar.gz",
        "sha256": hashlib.sha256(b"payload").hexdigest(),
        "install_target": "/opt/uhome/jellyfin",
    }
    fields.update(component_overrides)
    return UHOMEBundleManifest(
        bundle_id="uhome-test-001",
        uhome_version="1.0.0",
        sonic_version="1.3.1",
        schema_version=BUNDLE_SCHEMA_VERSION,
        created_at="2026-03-08T00:00:00Z",
        host_profile=UHOMEHostProfileRef(
            profile_id="standalone-linux",
            display_name="Standalone Linux Host",
            boot_mode="standalone",
        ),
        components=[UHOMEBundleComponent(**fields)],
    )


def test_a_real_bundle_cannot_verify_without_provenance():
    """Not synthetic, no provenance: digests alone are not a release artifact."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        bundle_dir = Path(tmp)
        manifest = _manifest_with_component(bundle_dir)

        result = verify_bundle(manifest, bundle_dir)
        assert result.valid is False
        assert any("missing provenance" in gap for gap in result.distributable_gaps)
        assert any("missing licence" in gap for gap in result.distributable_gaps)
        assert any("missing source_url" in gap for gap in result.distributable_gaps)
        assert result.missing == []
        assert result.corrupt == []


def test_a_provenance_complete_bundle_verifies_as_distributable():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        bundle_dir = Path(tmp)
        manifest = _manifest_with_component(
            bundle_dir,
            provenance="upstream-release",
            licence="GPL-2.0-only",
            source_url="https://jellyfin.org/downloads",
        )

        result = verify_bundle(manifest, bundle_dir)
        assert result.valid is True
        assert result.distributable_gaps == []


def test_a_component_marked_synthetic_never_passes_as_distributable():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        bundle_dir = Path(tmp)
        manifest = _manifest_with_component(
            bundle_dir,
            provenance=SYNTHETIC_PROVENANCE,
            licence="GPL-2.0-only",
            source_url="https://example.invalid/jellyfin",
        )

        result = verify_bundle(manifest, bundle_dir)
        assert result.valid is False
        assert any("synthetic fixture payload" in gap for gap in result.distributable_gaps)


def test_a_real_bundle_without_a_digest_cannot_verify():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        bundle_dir = Path(tmp)
        manifest = _manifest_with_component(
            bundle_dir,
            provenance="upstream-release",
            licence="GPL-2.0-only",
            source_url="https://jellyfin.org/downloads",
            sha256="",
        )

        result = verify_bundle(manifest, bundle_dir)
        assert result.valid is False
        assert any("missing sha256 digest" in gap for gap in result.distributable_gaps)

