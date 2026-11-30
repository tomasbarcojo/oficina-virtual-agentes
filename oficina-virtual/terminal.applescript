on run arguments
  set action to item 1 of arguments
  if not (application "Terminal" is running) then return ""
  tell application "Terminal"
    set itemsFound to {}
    repeat with wid in (get id of windows)
      try
        set tabCount to count tabs of window id wid
      on error
        set tabCount to 0
      end try
      repeat with ti from 1 to tabCount
        set currentTTY to tty of tab ti of window id wid
        if action is "list" then
          if currentTTY is not "" then set end of itemsFound to currentTTY
        else if currentTTY is item 2 of arguments then
          if action is "capture" then
            return contents of tab ti of window id wid
          else if action is "show" then
            set selected tab of window id wid to tab ti of window id wid
            set index of window id wid to 1
            activate
            return ""
          else if action is "send" then
            considering case and white space
              if (contents of tab ti of window id wid) does not contain (item 3 of arguments) then
                error "El panel cambió antes del envío." number 1001
              end if
            end considering
            do script (item 4 of arguments) in tab ti of window id wid
            return "sent"
          end if
        end if
      end repeat
    end repeat
    if action is "list" then
      set AppleScript's text item delimiters to linefeed
      return itemsFound as text
    end if
  end tell
  return ""
end run
