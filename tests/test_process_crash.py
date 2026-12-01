import os,subprocess,sys,time
import pytest
from pathlib import Path

@pytest.mark.parametrize("mode",["start","start-answer"])
def test_killed_process_recovers_checkpoint_without_repeating_completed_write(tmp_path,mode):
    script=Path(__file__).parent/'fixtures/crash_after_write.py'
    child=subprocess.Popen([sys.executable,str(script),mode,str(tmp_path)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        deadline=time.monotonic()+30
        while not (tmp_path/'ready-to-kill').exists():
            assert child.poll() is None,'process exited before tool receipt'
            assert time.monotonic()<deadline,'tool receipt deadline exceeded'
            time.sleep(.05)
    finally:
        child.kill();child.wait(timeout=10)
    restored=subprocess.run([sys.executable,str(script),'resume',str(tmp_path)],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=30)
    assert restored.returncode==0,restored.stderr
    assert 'CRASH_RECOVERY_OK' in restored.stdout
