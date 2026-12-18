"""Non-publishing project probes. Never logs tokens."""

from local import call

for state, expected in [
    ("Blender 相機鏡頭灰模遮擋檢查", "A"),
    ("Blender 設定燈光顏色與亮度", "B"),
    ("整理專案行事曆會議時段", "NONE"),
]:
    call(
        "manager",
        "/v1/decide",
        dict(
            state=state,
            expected=expected,
            criteria={
                "A": "Blender camera blocking and visibility",
                "B": "Blender lighting power and colors",
                "NONE": "Neither matches",
            },
        ),
    )
call(
    "manager",
    "/v1/decide",
    dict(
        state="Blender 鏡頭灰模規劃",
        criteria={"A": "Blender camera blocking", "NONE": "None of the above"},
        expected="A",
    ),
)
call("manager", "/v1/embed/probe", {})
