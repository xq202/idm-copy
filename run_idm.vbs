Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = rootDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then
    pyw = "pythonw.exe"
End If
If WScript.Arguments.Count > 0 Then
    pyw = WScript.Arguments(0)
End If
WshShell.CurrentDirectory = rootDir
WshShell.Run """" & pyw & """ -m idm", 0, False
