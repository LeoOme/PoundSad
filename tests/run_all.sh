#!/usr/bin/env bash
# Runs every test script. Tests that use the real PipeWire mic routing or KDE hotkeys refuse to
# run (exit 2, "SKIP") while PoundSad is open; quit it to run them all. test_nagare_integration
# needs NAGARE_DIR=<a Nagare checkout> (it runs Nagare's code against the real import server).
cd "$(dirname "${BASH_SOURCE[0]}")"
rc=0
skipped=0
for t in check_hotkey_format test_config_hotkeys test_hotkeys_watchdog test_hotkeys_native test_config_edits test_web_import test_ui_clicks test_timeline test_editor_ui test_language_card test_i18n \
         test_tray_autostart test_packaging_mode test_ffmpeg_sources test_ffmpeg_build test_import_server test_platform_port test_router_logic test_waveform test_engine_edits test_engine_fx test_engine_pause test_engine_seek test_router_instances test_video \
         test_audio_integration test_hotkeys_e2e test_nagare_integration; do
    out=$(timeout 300 python3 "$t.py" 2>&1)
    code=$?
    line=$(printf '%s\n' "$out" | grep -E "[0-9]+/[0-9]+ passed|SKIP" | tail -1)
    printf '%-26s %s\n' "$t" "${line:-exit $code}"
    if [ $code -eq 2 ] && printf '%s' "$out" | grep -q "^SKIP"; then
        skipped=1
    elif [ $code -ne 0 ]; then
        printf '%s\n' "$out" | grep -E "FAIL|Traceback|Error" | head -10 | sed 's/^/    /'
        rc=1
    fi
done
[ $skipped -eq 1 ] && echo "Some tests were skipped: see their SKIP line (quit PoundSad for the audio/KDE ones; NAGARE_DIR=<nagare checkout> for the Nagare one)."
exit $rc
