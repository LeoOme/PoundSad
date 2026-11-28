"""Settings page "Language" card: dropdown <-> Settings.language, restart notice, restart_hook.
Fake engine/router/hotkeys: no audio, no KDE. Runs in Italian (tests pin SOUNDBOARD_LANG=it)."""
import os
import sys
import tempfile

from _util import check, pump, summary

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)
from fakes import FakeEngine, FakeHotkeys, FakeRouter, build_library  # noqa: E402
from soundboard import i18n  # noqa: E402
from soundboard.config import Library  # noqa: E402
from soundboard.ui.main_window import MainWindow  # noqa: E402
from soundboard.ui.panels import LanguageCard, other_policy_options  # noqa: E402

tmp = tempfile.mkdtemp()
lib = build_library(tmp, 2)
w = MainWindow(lib, FakeEngine(lib), FakeRouter(), hotkeys=FakeHotkeys())
w.resize(1400, 850)
w.show()
pump(0.1)
card = w.settings_page.language
combo = card.combo


def choose(code: str) -> None:
    """Pick an entry like a user does (activated fires only on user interaction)."""
    i = combo.findData(code)
    combo.setCurrentIndex(i)
    combo.activated.emit(i)
    pump(0.05)


check("card is a LanguageCard on the Settings page", isinstance(card, LanguageCard))
titles = [lb.text() for lb in card.findChildren(type(card.notice.text)) if lb.objectName() == "cardTitle"]
check("title is bilingual while not in English", titles == ["Lingua · Language"], str(titles))
items = [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]
auto_name = i18n.LANGUAGES[i18n.system_language()]
check("dropdown: Automatica (<system language>), Italiano, English",
      items == [(f"Automatica ({auto_name})", "auto"), ("Italiano", "it"), ("English", "en")], str(items))
check("starts on the stored setting (auto), no notice",
      lib.settings.language == "auto" and combo.currentData() == "auto" and not card.notice.isVisibleTo(card))

# --- no restart hook on the window: notice without the button
check("window has no restart_hook yet", not hasattr(w, "restart_hook"))
choose("en")
check("choosing English stores language='en'", lib.settings.language == "en")
check("notice shown after the change", card.notice.isVisibleTo(card)
      and card.notice.text.text() == "Riavvia PoundSad per applicare la nuova lingua", card.notice.text.text())
check("no restart_hook -> button hidden", not card.notice.link.isVisibleTo(card))

# --- persisted
lib.flush()
check("selection persists in the config", Library(os.path.join(tmp, "cfg")).settings.language == "en")

# --- back to the language in use: nothing to restart for
choose("it")
check("choosing the current language again hides the notice",
      lib.settings.language == "it" and not card.notice.isVisibleTo(card))

# --- with a restart hook (set by app.py on the main window)
calls = []
w.restart_hook = lambda: calls.append(lib.settings.language)
choose("en")
check("restart_hook -> 'Riavvia ora' button shown", card.notice.link.isVisibleTo(card)
      and card.notice.link.text() == "Riavvia ora", card.notice.link.text())
card.notice.link.click()
pump(0.05)
check("button calls restart_hook once (after the setting is stored)", calls == ["en"], str(calls))

# hook attached after the notice appeared: picked up when the page is shown again
del w.restart_hook
card.sync()
check("hook removed -> button hidden again", card.notice.isVisibleTo(card) and not card.notice.link.isVisibleTo(card))
w.show_page(0)
pump(0.05)
w.restart_hook = lambda: calls.append("late")
w.show_page(w.pages.indexOf(w.settings_page))
pump(0.05)
check("hook added later -> button appears when Settings is shown", card.isVisible()
      and card.notice.link.isVisible())

# --- setting changed elsewhere: the dropdown follows, no write back
lib.update_settings(language="auto")
pump(0.05)
check("dropdown follows settings changed elsewhere", combo.currentData() == "auto")
expect = card._effective("auto") != i18n.current()
check("auto: notice only if the desktop language differs from the running one",
      card.notice.isVisibleTo(card) == expect, f"system={i18n.system_language()} current={i18n.current()}")

# --- choosing the already-stored value does nothing
before = lib.settings
choose("auto")
check("re-choosing the stored value writes nothing", lib.settings is before)

# --- no tr() at import time: a page built after switching to English is English
old_env = os.environ.get("SOUNDBOARD_LANG")
os.environ["SOUNDBOARD_LANG"] = "en"
try:
    i18n.init("en")
    w2 = MainWindow(lib, FakeEngine(lib), FakeRouter(), hotkeys=FakeHotkeys())
    c2 = w2.settings_page.language
    t2 = [lb.text() for lb in c2.findChildren(type(c2.notice.text)) if lb.objectName() == "cardTitle"]
    check("English: plain 'Language' title", t2 == ["Language"], str(t2))
    check("English: 'Automatic (...)' entry", c2.combo.itemText(0).startswith("Automatic ("), c2.combo.itemText(0))
    check("English: policy options translated at use", other_policy_options()[0][1] == "Overlap")
    lib.update_settings(language="it")
    c2._changed = True
    c2.sync()
    check("English notice text", c2.notice.text.text() == "Restart PoundSad to apply the new language"
          and c2.notice.link.text() in ("", "Restart now"), c2.notice.text.text())
    w2.close()
finally:
    if old_env is None:
        os.environ.pop("SOUNDBOARD_LANG", None)
    else:
        os.environ["SOUNDBOARD_LANG"] = old_env
    i18n.init(None)
check("back to Italian", other_policy_options()[0][1] == "Sovrapponi")

sys.exit(summary())
