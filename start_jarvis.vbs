Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)

Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = baseDir
WshShell.Run """" & baseDir & "\venv\Scripts\pythonw.exe"" """ & baseDir & "\jarvis.py""", 0, False
