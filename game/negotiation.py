"""Private council estimates. Positive margins mean the leader would sign."""
REBELLIONS = {"revolt", "succession", "crown"}


def margin(view, council, opponent, pact, *, reverse=False):
    """Evaluate white peace from either side of one coalition battle report."""
    traits = council.get("traits", {})
    opinion = council.get("views", {}).get(opponent, {}).get("opinion", 0)
    ours, theirs = view["strength"], view["enemy_strength"]
    exhaustion, enemy = view["own"], view["enemy"]
    score = view["score"]
    if reverse:
        ours, theirs = theirs, ours
        exhaustion, enemy = enemy, exhaustion
        score = -score

    pressure = -22 + .85 * exhaustion - .15 * enemy - .65 * score
    pressure += 20 * (theirs - ours) / max(1, theirs + ours)
    pressure += 32 * bool(council.get("emergency"))
    pressure += min(12, 2 * council.get("distress_weeks", 0))
    pressure += .15 * max(-100, min(100, opinion))
    for trait, weight in (("aggression", .12), ("pride", .10), ("vengefulness", .08)):
        pressure += weight * (50 - traits.get(trait, 50))
    if pact.get("reason") in REBELLIONS:
        pressure -= 10
        if pact.get("aggressor") != opponent:
            # A rebel signing white peace forfeits the challenge.
            pressure -= 10 + .2 * (traits.get("ambition", 50) - 50)
    from game.war_aims import adjustment as objective_pressure
    if pact.get("aim"):
        leader=(view["opposition"] if reverse else view["side"])[0]
        pressure+=objective_pressure(pact,leader)
    from game.war_outlook import adjustment
    pressure += adjustment(view.get("outlooks",(None,None))[int(reverse)],council)
    return round(pressure, 2)


def agreement(left, right, left_gold, right_gold):
    """Return signed reparations to the left, zero for white peace, None for war."""
    if min(left, right) >= 0:
        return 0
    if left + right < 0:
        return None
    # Match warfare.cost: five gold buys one point of concessions.
    from math import ceil
    if left < 0:
        amount = ceil(-left * 5)
        if amount <= right_gold and amount / 5 <= right:
            return amount
    else:
        amount = ceil(-right * 5)
        if amount <= left_gold and amount / 5 <= left:
            return -amount
    return None
