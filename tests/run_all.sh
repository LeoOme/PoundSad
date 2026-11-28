#!/usr/bin/env bash
# Runs every test script. Audio/KDE tests refuse to run while the Soundboard app is open.
cd "$(dirname "${BASH_SOURCE[0]}")"
rc=0
for t in check_hotkey_format test_config_hotkeys test_ui_clicks test_router_instances \
         test_video test_audio_integration test_hotkeys_e2e; do
    out=$(timeout 300 python3 "$t.py" 2>&1)
    code=$?
    line=$(printf '%s\n' "$out" | grep -E "passed|SKIP" | tail -1)
    printf '%-26s %s\n' "$t" "${line:-exit $code}"
    if [ $code -ne 0 ]; then
        printf '%s\n' "$out" | grep -E "FAIL|Traceback|Error" | head -10 | sed 's/^/    /'
        rc=1
    fi
done
exit $rc
