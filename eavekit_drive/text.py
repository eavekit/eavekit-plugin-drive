"""后端的文字：T("键", 参数=值)。中英文在 locales/ 里，键和参数要一样，检查工具会核对。"""

from eavekit import i18n

T = i18n.of(__package__)


def why(e: BaseException) -> str:
    """报错里的话。自己写的能换语言，别的库报的照原样。"""
    return e.args[0] if e.args and isinstance(e.args[0], i18n.Text) else str(e)
