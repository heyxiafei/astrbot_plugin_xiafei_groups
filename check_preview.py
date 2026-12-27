"""在发行目录中运行。只读取合成样例，所有试问、编辑和审核都在内存中。"""
from __future__ import annotations

import group_admin as admin
from followup import Recent


def check(condition, case):
    if not condition:
        raise SystemExit(f"未通过 · {case}")


def main():
    state = admin.seed()
    printing, ai, home = state["spaces"]

    def ask(room, text, mention=True):
        return admin.simulate(room, admin.project(state), dict(text=text, mention=mention), None)["reply"]

    question = "新手怎么入门？"
    for room, expected in ((printing, "试打模型"), (ai, "两种提问方式"), (home, "2.4 GHz")):
        reply = ask(room, question)
        check(expected in reply and "出处" in reply, room["topic"])
        print(f"✓ {room['topic']} · {question}\n{reply}")
    check(not ask(printing, question, False), "普通发言")
    check(not ask(printing, "大家早上好"), "闲聊")
    check("试打收纳箱" in ask(printing, "查作品 试打箱"), "本群作品")
    check(ask(home, "查作品 试打箱") == "本群暂时没有匹配的已审核资料。", "跨群查找")
    print("✓ 未点名和闲聊静默，查不到其他群的作品")

    printing["answer_policy"] = admin.policy(infer_experience=True, two_turn=True)
    for second, level, expected in (("没动过", "beginner", "回抽就是"),
                                    ("回抽距离和速度都单独测试过了。", "advanced", "空移路线")):
        recent, hints = Recent(), Recent()
        request = dict(text="PLA 拉丝怎么办？", mention=True, page=admin.uid(),
                       previous=None, scenario="none", version=state["version"])
        files = admin.project(state)
        first = admin.simulate(printing, files, request, recent, hints)
        check(first.get("probe") == "拉丝" and "双柱" in first["reply"], "普通版和澄清")
        request.update(previous=first["cursor"], text=second)
        answer = admin.simulate(printing, files, request, recent, hints)
        check(answer.get("used_detail") == level and expected in answer["reply"], second)
        print(f"✓ PLA 拉丝怎么办？ → {second}\n{answer['reply']}")

    entry = dict(title="集合地点", aliases=[], content="周六在模型展厅集合。", source="合成活动公告")
    request = dict(key=admin.key(printing), version=state["version"], kind="memories")
    admin.edit(state, printing, dict(request, op="save", id=None, value=entry))
    query = "查群记忆 集合地点"
    check(not ask(printing, query), "待审")
    review = dict(request, op="review", id=printing["memories"][-1]["id"])
    admin.edit(state, printing, dict(review, value="approve"))
    check(entry["content"] in ask(printing, query) and not ask(ai, query), "审核和隔离")
    admin.edit(state, printing, dict(review, value="withdraw"))
    check(not ask(printing, query), "撤回")
    print("✓ 群记忆待审不答，审核后仅本群可查，撤回后静默")
    print("离线自测通过")


if __name__ == "__main__":
    main()
