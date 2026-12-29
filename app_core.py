from flask import Blueprint

filters = Blueprint("filters", __name__)


@filters.app_template_filter('format_number')
def format_number(value):
    try:
        v = int(value)
        return f"{v:,}"
    except (ValueError, TypeError):
        return value

@filters.app_template_filter('benefit_label')
def benefit_label(key):
    conversions = {
        'wood_to_planks_rate': 'Wood → Planks',
        'stone_to_slabs_rate': 'Stone → Slabs',
        'ore_to_metal_rate': 'Ore → Metal',
        'metal_to_tools_rate': 'Metal → Tools',
        'max_wood_input_per_tick': 'Max Wood / tick',
        'max_stone_input_per_tick': 'Max Stone / tick',
        'max_ore_input_per_tick': 'Max Ore / tick',
        'max_metal_input_per_tick': 'Max Metal / tick',
    }
    if key in conversions:
        return conversions[key]
    return key.replace('_', ' ').title()

@filters.app_template_filter('benefit_value')
def benefit_value(value):
    if isinstance(value, float) and 0 < value < 1:
        return f"{value * 100:.0f}%"
    try:
        v = int(value)
        return f"{v:,}"
    except (ValueError, TypeError):
        return str(value)
