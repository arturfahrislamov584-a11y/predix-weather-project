' Запуск shadow_intraday.cmd без видимого окна консоли (окно скрыто, style 0).
Dim sh, fso, dir, q
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
q = Chr(34)
WScript.Quit sh.Run(q & dir & "\shadow_intraday.cmd" & q, 0, True)
