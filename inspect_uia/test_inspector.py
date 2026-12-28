"""Isolated compilation. No valid window, account, or control is ever supplied."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / 'Inspector.cs'


class Contract(unittest.TestCase):
    def test_no_control_or_text_operations(self):
        source = SOURCE.read_text(encoding='utf-8')
        forbidden = r'\b(?:NameProperty|ValuePattern|TextPattern|InvokePattern|SelectionItemPattern|SetFocus|SendInput|SetForegroundWindow|ShowWindow|SetCursorPos|GetWindowText|MoveWindowToDesktop|mouse_event|keybd_event|SendMessage|PostMessage|ReadProcessMemory|File|HttpClient)\b|\.Current\.Name\b'
        self.assertNotRegex(source, forbidden)

    def test_native_import_allowlist(self):
        source = SOURCE.read_text(encoding='utf-8')
        imports = re.findall(r'extern \w+ (\w+)\(', source)
        self.assertCountEqual(imports, ['GetForegroundWindow','GetWindowThreadProcessId',
                                      'IsWindowVisible','IsIconic','GetAncestor','DwmGetWindowAttribute'])


@unittest.skipUnless(os.name=='nt','Windows .NET Framework required')
class Offline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sdk = Path(os.environ['SystemRoot']) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319'
        scratch = tempfile.TemporaryDirectory(dir=ROOT)
        cls.addClassCleanup(scratch.cleanup)
        here = Path(scratch.name)
        cls.exe = here/'Inspect.exe'
        fixture = here/'Offline.cs'
        fixture.write_text("""
using RelayInspection;
class Offline {
    public static int Main(){
        int n=0;
        if (!Inspector.Stable(()=>{n++;return "same";}) || n!=3) return 1;
        n=0;
        if (Inspector.Stable(()=>++n==2?"changed":"initial") || n!=2) return 2;
        if (Inspector.Stable(()=>null)) return 3;
        return 0;
    }
}
""",encoding='utf-8')
        base = [str(sdk/'csc.exe'), '/nologo','/target:exe','/lib:'+str(sdk/'WPF'),
                '/r:UIAutomationClient.dll,UIAutomationTypes.dll,WindowsBase.dll']
        subprocess.run(base+['/out:'+str(cls.exe),str(SOURCE)],check=True,timeout=20)
        cls.fixture=here/'Offline.exe'
        subprocess.run(base+['/main:Offline','/out:'+str(cls.fixture),str(SOURCE),str(fixture)],
                       check=True,timeout=20)

    def test_stability_and_drift(self):
        subprocess.run([str(self.fixture)],check=True,timeout=4)

    def test_unbound_and_bad_args(self):
        for args,reason,code in [([], 'UNBOUND',0),(['invalid'],'INVALID_ARGUMENT',2),
                                 (['0','0','field'],'INVALID_ARGUMENT',2),
                                 (['1','1',' '],'INVALID_ARGUMENT',2)]:
            result=subprocess.run([str(self.exe)]+args,capture_output=True,text=True,timeout=4)
            self.assertEqual(result.returncode,code)
            self.assertEqual(result.stdout.strip(),reason+' STOPPED read_body=false send_allowed=false')


if __name__=='__main__':
    unittest.main()
