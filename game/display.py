from game.rules import clamp


def format_meter_value(value):
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "0"
    return f"{int(round(numeric)):,}"


def format_decimal_value(value, digits=2):
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "0"
    return f"{numeric:,.{digits}f}"


def build_meter_segments(current, cap, delta=0):
    try:
        current_val = float(current)
    except (TypeError, ValueError):
        current_val = 0
    try:
        cap_val = float(cap)
    except (TypeError, ValueError):
        cap_val = 0
    try:
        delta_val = float(delta)
    except (TypeError, ValueError):
        delta_val = 0

    current_val = max(0, current_val)
    cap_val = max(0, cap_val)
    increase = max(0, delta_val)
    loss = max(0, -delta_val)

    over = max(0, current_val - cap_val)
    base_current = current_val - over

    scale = max(cap_val, base_current + over + increase + loss, 1)
    segments = []

    def add_segment(class_name, value):
        if value <= 0:
            return
        width = (value / scale) * 100
        segments.append({"class": class_name, "width": round(width, 2)})

    add_segment("loss", loss)
    add_segment("current", base_current)
    add_segment("increase", increase)
    add_segment("over", over)
    return segments


def build_center_meter(current, delta):
    try:
        current_val = float(current)
    except (TypeError, ValueError):
        current_val = 0
    try:
        delta_val = float(delta)
    except (TypeError, ValueError):
        delta_val = 0

    current_clamped = clamp(current_val, -100, 100)
    next_clamped = clamp(current_val + delta_val, -100, 100)
    delta_clamped = next_clamped - current_clamped
    current_offset = (current_clamped / 100) * 50
    delta_offset = (delta_clamped / 100) * 50

    current_start = 50
    current_end = 50 + current_offset
    if current_offset < 0:
        current_start, current_end = current_end, current_start

    delta_start = 50 + current_offset
    delta_end = delta_start + delta_offset
    if delta_offset < 0:
        delta_start, delta_end = delta_end, delta_start

    segments = []
    current_width = max(0, current_end - current_start)
    if current_width > 0:
        segments.append(
            {
                "class": "positive" if current_clamped >= 0 else "negative",
                "left": round(current_start, 2),
                "width": round(current_width, 2),
            }
        )
    delta_width = max(0, delta_end - delta_start)
    if delta_width > 0:
        segments.append(
            {
                "class": "gain" if delta_val >= 0 else "loss",
                "left": round(delta_start, 2),
                "width": round(delta_width, 2),
            }
        )
    return segments


def net_change_class(net_value, stockpile_value):
    try:
        net_val = float(net_value)
    except (TypeError, ValueError):
        return ""
    try:
        stock_val = float(stockpile_value)
    except (TypeError, ValueError):
        stock_val = 0
    if net_val > 0:
        return "positive"
    if net_val < 0:
        if stock_val + net_val < 0:
            return "negative-critical"
        return "negative"
    return ""
