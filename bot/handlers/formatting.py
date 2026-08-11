from html import escape


def _encouragement(score: int) -> str:
    if score >= 9:
        return "🌟 Outstanding — you nailed this one!"
    if score >= 7:
        return "🚀 Great job — you're interview-ready on this topic!"
    if score >= 5:
        return "💪 Solid effort — you're on the right track, keep going!"
    if score >= 3:
        return "🌱 Good attempt — every answer makes you sharper!"
    return "🔥 Keep practising — showing up is how you improve!"


def format_feedback(feedback: dict, index: int, total: int | None = None) -> str:
    score = feedback.get("score", 0)
    clarity = feedback.get("english_clarity", 0)
    strengths = feedback.get("strengths", [])
    gaps = feedback.get("gaps", [])
    hint = feedback.get("ideal_answer_hint", "")

    header = f"question {index}" if total is None else f"question {index}/{total}"
    lines = [f"<b>Feedback — {header}</b>"]
    lines.append(f"⭐ Score: <b>{score}/10</b>   🗣 English clarity: <b>{clarity}/10</b>")

    if strengths:
        lines.append("\n<b>✅ Strengths</b>")
        lines.extend(f"• {escape(str(s))}" for s in strengths)
    if gaps:
        lines.append("\n<b>🔧 To improve</b>")
        lines.extend(f"• {escape(str(g))}" for g in gaps)
    if hint:
        lines.append(f"\n<b>💡 Hint:</b> {escape(str(hint))}")

    if not feedback.get("no_answer"):
        lines.append(f"\n{_encouragement(int(score))}")

    return "\n".join(lines)


def format_summary(position: str, scores: list[int], categories: dict) -> str:
    if scores:
        avg = round(sum(scores) / len(scores), 1)
    else:
        avg = 0

    lines = [
        "<b>🏁 Session complete!</b>",
        f"Role: <b>{escape(position)}</b>",
        f"Questions answered: <b>{len(scores)}</b>",
        f"Average score: <b>{avg}/10</b>",
    ]

    if categories:
        lines.append("\n<b>By category</b>")
        for category, cat_scores in categories.items():
            cat_avg = round(sum(cat_scores) / len(cat_scores), 1)
            lines.append(f"• {escape(category)}: {cat_avg}/10")

    weak = sorted(categories.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))[:2]
    if weak:
        lines.append("\n<b>📚 Focus next on</b>")
        lines.extend(f"• {escape(c)}" for c, _ in weak)

    lines.append(
        "\nSend /next to keep practising, or /start for a new session. Great work! 💪"
    )
    return "\n".join(lines)
