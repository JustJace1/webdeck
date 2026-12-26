sub init()
    m.top.backgroundUri = ""
    m.top.backgroundColor = "0x000000FF"
    m.canvas = m.top.findNode("canvas")
    m.top.setFocus(true)
end sub

' Left/right pick a piece, OK turns auto-cycling on or off.
function onKeyEvent(key as string, press as boolean) as boolean
    if not press then return false
    if key = "right" or key = "left"
        direction = 1
        if key = "left" then direction = -1
        ' 5 = number of pieces
        m.canvas.autoCycle = false
        m.canvas.piece = (m.canvas.piece + direction + 5) mod 5
        return true
    else if key = "OK"
        m.canvas.autoCycle = not m.canvas.autoCycle
        return true
    end if
    return false
end function
