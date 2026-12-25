"""Takes repeated work out of qfluentwidgets' style sheets.

The library puts two Python event filters on every widget it styles, and both
run for every single event of that widget, only to hear of a custom style
sheet or of a lazy change of theme. It also opens its built-in sheet and fills
in the colours anew for every widget. A list of 300 mods has more than 1,500
such widgets.

:func:`start` replaces that with calls at the two places that need them and
with a memory of what was filled in. Every widget still ends up with the same
style sheet. A version of the library that looks different is left alone.
"""
from __future__ import annotations

import logging
from functools import lru_cache

logger = logging.getLogger(__name__)
_ON = False

#: the names used by each part of ``style_sheet`` that is replaced or relied
#: on. A changed part uses other names, and then nothing is replaced.
_EXPECTED = {
    "CustomStyleSheetWatcher.eventFilter": {
        "type", "QEvent", "DynamicPropertyChange", "eventFilter",
        "QDynamicPropertyChangeEvent", "propertyName", "data", "decode",
        "CustomStyleSheet", "LIGHT_QSS_KEY", "DARK_QSS_KEY", "addStyleSheet"},
    "DirtyStyleSheetWatcher.eventFilter": {
        "type", "QEvent", "Type", "Paint", "property", "eventFilter",
        "setProperty", "styleSheetManager", "widgets", "setStyleSheet",
        "getStyleSheet", "source"},
    "CustomStyleSheet.setCustomStyleSheet": {
        "setLightStyleSheet", "setDarkStyleSheet"},
    "CustomStyleSheet.setLightStyleSheet": {
        "widget", "setProperty", "LIGHT_QSS_KEY"},
    "CustomStyleSheet.setDarkStyleSheet": {
        "widget", "setProperty", "DARK_QSS_KEY"},
    "StyleSheetManager.register": {
        "isinstance", "str", "StyleSheetFile", "widgets", "destroyed",
        "connect", "installEventFilter", "CustomStyleSheetWatcher",
        "DirtyStyleSheetWatcher", "StyleSheetCompose", "CustomStyleSheet",
        "source", "add", "deregister"},
    "updateStyleSheet": {
        "list", "styleSheetManager", "items", "visibleRegion", "isNull",
        "setStyleSheet", "qconfig", "theme", "register", "setProperty",
        "RuntimeError", "append", "deregister"},
    "getStyleSheetFromFile": {
        "QFile", "open", "ReadOnly", "str", "readAll", "close"},
    "renderQss": {
        "QssTemplate", "ThemeColor", "_member_map_", "values", "value",
        "name", "join", "qconfig", "get", "fontFamilies", "safe_substitute"},
    "ThemeColor.name": {"color", "name"},
    "ThemeColor.color": {
        "qconfig", "get", "_cfg", "themeColor", "getHsvF", "isDarkTheme",
        "DARK_1", "DARK_2", "DARK_3", "LIGHT_1", "LIGHT_2", "LIGHT_3",
        "QColor", "fromHsvF", "min"},
}


def _names(code) -> set[str]:
    """Every name a function uses, those of its lambdas and loops too."""
    found = set(code.co_names)
    for const in code.co_consts:
        if hasattr(const, "co_names"):
            found |= _names(const)
    return found


def _as_expected(style_sheet) -> bool:
    for path, expected in _EXPECTED.items():
        part = style_sheet
        for name in path.split("."):
            part = getattr(part, name, None)
        code = getattr(part, "__code__", None)
        # super() is a name in some versions of Python and none in others
        if code is None or _names(code) - {"super"} != expected:
            logger.info("qfluentwidgets' %s is not the one known; its style "
                        "sheets stay as they are", path)
            return False
    return True


def start() -> bool:
    """Replace the slow parts, once; before the first widget is made.

    Returns whether they are replaced.
    """
    global _ON
    if _ON:
        return True
    from qfluentwidgets.common import style_sheet
    if not _as_expected(style_sheet) or style_sheet.styleSheetManager.widgets:
        return False
    _ON = True
    _filters(style_sheet)
    _sheets(style_sheet)
    return True


def _filters(style_sheet) -> None:
    custom = style_sheet.CustomStyleSheet
    manager = style_sheet.styleSheetManager
    dirty_watcher = style_sheet.DirtyStyleSheetWatcher
    update = style_sheet.updateStyleSheet

    def set_qss(self, **sheets: str):
        """Keep the sheets at the widget, and dress it again if one is new.

        A sheet that is there already changed nothing before either: Qt
        reports a property only when its value is another.
        """
        widget = self.widget
        if widget:
            new = False
            for key, qss in sheets.items():
                if widget.property(key) != qss:
                    widget.setProperty(key, qss)
                    new = True
            if new and widget in manager.widgets:
                style_sheet.addStyleSheet(widget, custom(widget))
        return self

    light, dark = custom.LIGHT_QSS_KEY, custom.DARK_QSS_KEY
    custom.setCustomStyleSheet = lambda self, lightQss, darkQss: set_qss(
        self, **{light: lightQss, dark: darkQss})
    custom.setLightStyleSheet = lambda self, qss: set_qss(self, **{light: qss})
    custom.setDarkStyleSheet = lambda self, qss: set_qss(self, **{dark: qss})

    watched = style_sheet.weakref.WeakSet()

    def updateStyleSheet(lazy=False):
        """A lazy change is the only one that waits for a widget's next
        paint, so only then the widgets are watched."""
        if lazy:
            for widget in list(manager.widgets):
                if widget not in watched:
                    try:
                        widget.installEventFilter(dirty_watcher(widget))
                    except RuntimeError:
                        continue            # gone; update() takes it out
                    watched.add(widget)
        update(lazy)

    style_sheet.updateStyleSheet = updateStyleSheet
    # Qt takes "no filter" and does nothing
    style_sheet.CustomStyleSheetWatcher = lambda widget: None
    style_sheet.DirtyStyleSheetWatcher = lambda widget: None


def _sheets(style_sheet) -> None:
    read, render = style_sheet.getStyleSheetFromFile, style_sheet.renderQss
    qconfig = style_sheet.qconfig
    built_in = lru_cache(maxsize=256)(read)

    def getStyleSheetFromFile(file):
        # only what is built in can't change
        if isinstance(file, str) and file.startswith(":/qfluentwidgets/"):
            return built_in(file)
        return read(file)

    @lru_cache(maxsize=512)
    def rendered(qss: str, *_theme) -> str:
        return render(qss)

    def renderQss(qss: str):
        # all that the colours and the fonts are made from
        return rendered(
            qss, style_sheet.isDarkTheme(),
            qconfig.get(qconfig._cfg.themeColor).getHsvF(),
            tuple(qconfig.get(qconfig.fontFamilies)))

    style_sheet.getStyleSheetFromFile = getStyleSheetFromFile
    style_sheet.renderQss = renderQss
