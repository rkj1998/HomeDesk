Option Explicit

Dim fso, shell, scriptDir, pythonwPath, launcherPath, psScript, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonwPath = fso.BuildPath(scriptDir, "venv\Scripts\pythonw.exe")
launcherPath = fso.BuildPath(scriptDir, "launcher.py")
psScript = fso.BuildPath(scriptDir, "start_homedesk.ps1")

shell.CurrentDirectory = scriptDir

If fso.FileExists(pythonwPath) And fso.FileExists(launcherPath) Then
    cmd = """" & pythonwPath & """ """ & launcherPath & """"
    shell.Run cmd, 0, False
Else
    cmd = "powershell.exe -ExecutionPolicy Bypass -File """ & psScript & """"
    shell.Run cmd, 1, False
End If
