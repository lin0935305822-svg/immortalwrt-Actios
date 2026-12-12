#!/usr/bin/env python3
"""Ensure the actual workflow policy rejects unintended publication/cleanup."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    root = parser.parse_args().root.resolve()
    name = '.github/workflows/Build_高通410 imm.yml'
    workflow = (root / name).read_text()
    variants = [
        (workflow, True),
        (workflow.replace('        default: false\n', '        default: true\n', 1), False),
        (workflow.replace("UPLOAD_RELEASE: ${{ inputs.publish_release && 'true' || 'false' }}",
                          'UPLOAD_RELEASE: true'), False),
        (workflow.replace('if: always() && inputs.publish_release && !inputs.ramoops_diag',
                          'if: always() && !inputs.ramoops_diag'), False),
    ]
    assert all(candidate != workflow for candidate, accepted in variants if not accepted)
    with tempfile.TemporaryDirectory(prefix='ufi003-candidate-workflow-') as directory:
        fixture = Path(directory)
        (fixture / name).parent.mkdir(parents=True)
        (fixture / 'scripts').mkdir()
        (fixture / 'scripts/run_ufi003_preflight.sh').write_bytes(
            (root / 'scripts/run_ufi003_preflight.sh').read_bytes())
        for candidate, accepted in variants:
            (fixture / name).write_text(candidate)
            result = subprocess.run(['/bin/sh', str(root / 'scripts/verify_ufi003_workflow_policy.sh'),
                                     str(fixture)], capture_output=True, text=True)
            assert (result.returncode == 0) == accepted, result.stdout + result.stderr
    print('UFI003 candidate workflow gate passed: default publication and unrelated cleanup regressions rejected.')


if __name__ == '__main__':
    main()
