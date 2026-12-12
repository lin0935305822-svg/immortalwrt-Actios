# UFI003 Wi-Fi recovery build candidate

This candidate is based on upstream control-repository main
`ba8323eef82242c3b89166f13b3031835f241b90`. Only the reviewed scan band/channel,
STA recovery, VCI boot-policy and source/image-gate changes were transplanted from
the older development worktree. Unrelated Runner/mobile/runtime-preparation changes
were excluded. Existing libffi restoration, taskset image checks, local-control
setup regression and mainline native UI code were retained.

The accompanying review reports describe the original development worktree before
this transplant; their old branch-divergence and uncommitted-state statements are
historical. This candidate branch inherits remote main directly.

Workflow dispatch defaults to Actions artifacts only. Release publication and the
existing release-related cleanup require explicit `publish_release=true`; this test
build leaves it false. Source/image checks do not substitute for physical acceptance.
No production publication or device flash is authorized by this candidate record.

Required validation before dispatch: focused STA/WCN36xx/VCI/image regressions,
complete unified preflight in Linux, staged-source regression, diff inspection and
staged release hygiene. Build outputs must later match the committed source and
embedded provenance. A separate record will report the actual run, artifact hashes,
image checks and any subsequent physical observations.
