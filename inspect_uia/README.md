# Windows UIA metadata inspection

This console probe is independent of the server. It starts unbound, takes at most three samples and exits stopped. It cannot send or change a window. It does not request window titles, UI text, account names, message contents or values.

From the project root, run the offline checks with `python -B -X utf8 .\inspect_uia\test_inspector.py`. Tests compile in a temporary directory and use synthetic strings only. They do not open an application window.

Build with Windows PowerShell and the 64-bit .NET Framework 4 compiler.

~~~powershell
$f = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
& "$f\csc.exe" /nologo /target:exe /out:inspect_uia\Inspect.exe "/lib:$f\WPF" /r:UIAutomationClient.dll,UIAutomationTypes.dll,WindowsBase.dll .\inspect_uia\Inspector.cs
.\inspect_uia\Inspect.exe
~~~

For one explicitly selected target only, pass its decimal process ID, decimal top-level window handle and one exact non-sensitive control AutomationId in that order. Use local values and do not include private text in arguments.

~~~powershell
.\inspect_uia\Inspect.exe $targetProcessId $targetWindowHandle $controlAutomationId
~~~

The process, window, active desktop, foreground window, runtime IDs and control metadata must remain stable. Missing or ambiguous controls, inaccessible windows, inactive desktops, minimization or a timeout fail closed. No lookup by title, automatic rebinding or persistent storage. Stability only describes the samples. It proves neither account identity nor authorization. Exit 0 means unbound or stable, 2 means invalid arguments and 3 means observation failed. Inspect the printed status as well as the exit code.
