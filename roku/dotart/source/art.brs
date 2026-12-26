' Pure drawing code: no SceneGraph calls, so it also runs off-device.
' A frame is COLS*ROWS integers: 0 = unlit, 1 = white, 2 = red.

function gridCols() as integer
    return 32
end function

function gridRows() as integer
    return 18
end function

function pieceNames() as object
    return ["clock", "heart", "wave", "rain", "orbit"]
end function

function blankFrame() as object
    f = []
    for i = 1 to gridCols() * gridRows()
        f.push(0)
    end for
    return f
end function

sub plot(f as object, x as integer, y as integer, c as integer)
    if x < 0 or x >= gridCols() or y < 0 or y >= gridRows() then return
    f[y * gridCols() + x] = c
end sub

' t counts ticks (10 per second).
function drawPiece(name as string, t as integer, hour as integer, minute as integer, second as integer) as object
    f = blankFrame()
    if name = "clock"
        drawClock(f, hour, minute, second)
    else if name = "heart"
        drawHeart(f, t)
    else if name = "wave"
        drawWave(f, t)
    else if name = "rain"
        drawRain(f, t)
    else if name = "orbit"
        drawOrbit(f, t)
    end if
    return f
end function

sub drawDigit(f as object, digit as integer, left as integer, top as integer)
    font = ["01110100011001110101110011000101110", "00100011000010000100001000010001110", "01110100010000100010001000100011111", "11111000100010000010000011000101110", "00010001100101010010111110001000010", "11111100001111000001000011000101110", "00110010001000011110100011000101110", "11111000010001000100010000100001000", "01110100011000101110100011000101110", "01110100011000101111000010001001100"]
    glyph = font[digit]
    for y = 0 to 6
        for x = 0 to 4
            if Mid(glyph, y * 5 + x + 1, 1) = "1" then plot(f, left + x, top + y, 1)
        end for
    end for
end sub

sub drawClock(f as object, hour as integer, minute as integer, second as integer)
    drawDigit(f, hour \ 10, 2, 5)
    drawDigit(f, hour mod 10, 8, 5)
    drawDigit(f, minute \ 10, 19, 5)
    drawDigit(f, minute mod 10, 25, 5)
    for x = 15 to 16
        plot(f, x, 7, 2)
        plot(f, x, 9, 2)
    end for
    for x = 0 to second \ 2
        plot(f, x + 1, 14, 2)
    end for
end sub

sub drawHeart(f as object, t as integer)
    ' lub-dub, then rest
    beat = t mod 12
    size = 5.6
    if beat = 0 or beat = 3 then size = 6.6
    if beat = 1 or beat = 4 then size = 6.1
    for y = 0 to gridRows() - 1
        for x = 0 to gridCols() - 1
            u = (x - 15.5) / size
            v = (9.5 - y) / size
            a = u * u + v * v - 1
            if a * a * a - u * u * v * v * v <= 0 then plot(f, x, y, 2)
        end for
    end for
end sub

sub drawWave(f as object, t as integer)
    for x = 0 to gridCols() - 1
        a = Int(8.5 + 5 * Sin(x * 0.35 + t * 0.25) + 0.5)
        b = Int(8.5 + 3 * Sin(x * 0.55 - t * 0.18) + 0.5)
        plot(f, x, b, 2)
        plot(f, x, a, 1)
        plot(f, x, a + 1, 1)
    end for
end sub

sub drawRain(f as object, t as integer)
    for x = 0 to gridCols() - 1
        speed = 1 + (x * 7) mod 3
        head = ((t * speed) \ 3 + x * 13) mod 30
        for k = 0 to 3
            c = 1
            if k = 0 and x mod 7 = 3 then c = 2
            plot(f, x, head - k, c)
        end for
    end for
end sub

sub drawOrbit(f as object, t as integer)
    for y = 0 to gridRows() - 1
        for x = 0 to gridCols() - 1
            dx = x - 15.5
            dy = y - 8.5
            if dx * dx + dy * dy <= 12 then plot(f, x, y, 1)
        end for
    end for
    for k = 0 to 5
        angle = (t - k) * 0.12
        x = Int(15.5 + 13 * Cos(angle) + 0.5)
        y = Int(8.5 + 7 * Sin(angle) + 0.5)
        c = 1
        if k = 0 then c = 2
        plot(f, x, y, c)
    end for
end sub
