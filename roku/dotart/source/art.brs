' Pure drawing code: no SceneGraph calls, so it also runs off-device.
' A frame is COLS*ROWS integers: 0 = unlit, 1 = white, 2 = red.

function gridCols() as integer
    return 64
end function

function gridRows() as integer
    return 36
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

' Lights every dot within radius r of the segment (x1,y1)-(x2,y2).
sub drawStroke(f as object, x1 as float, y1 as float, x2 as float, y2 as float, r as float, c as integer)
    dx = x2 - x1
    dy = y2 - y1
    length = dx * dx + dy * dy
    left = x1
    right = x2
    if x2 < x1
        left = x2
        right = x1
    end if
    top = y1
    bottom = y2
    if y2 < y1
        top = y2
        bottom = y1
    end if
    for y = Int(top - r) to Int(bottom + r) + 1
        for x = Int(left - r) to Int(right + r) + 1
            u = 0.0
            if length > 0 then u = ((x - x1) * dx + (y - y1) * dy) / length
            if u < 0 then u = 0.0
            if u > 1 then u = 1.0
            ex = x - x1 - u * dx
            ey = y - y1 - u * dy
            if ex * ex + ey * ey <= r * r then plot(f, x, y, c)
        end for
    end for
end sub

' Each digit is a list of x,y points in a 9 x 16 box, joined in order.
sub drawDigit(f as object, digit as integer, left as integer, top as integer)
    shapes = [
        [2,0, 7,0, 9,2, 9,14, 7,16, 2,16, 0,14, 0,2, 2,0],
        [1,3, 5,0, 5,16],
        [0,3, 2,0, 7,0, 9,2, 9,5, 0,16, 9,16],
        [0,0, 9,0, 4,7, 7,7, 9,9, 9,14, 7,16, 2,16, 0,14],
        [7,16, 7,0, 0,11, 9,11],
        [9,0, 0,0, 0,7, 7,7, 9,9, 9,14, 7,16, 2,16, 0,14],
        [8,0, 4,0, 0,6, 0,14, 2,16, 7,16, 9,14, 9,9, 7,7, 0,7],
        [0,0, 9,0, 3,16],
        [2,0, 7,0, 9,2, 9,5, 7,7, 2,7, 0,5, 0,2, 2,0, 2,7, 0,9, 0,14, 2,16, 7,16, 9,14, 9,9, 7,7],
        [9,9, 2,9, 0,7, 0,2, 2,0, 7,0, 9,2, 9,10, 5,16, 1,16]
    ]
    p = shapes[digit]
    for i = 0 to p.count() - 4 step 2
        drawStroke(f, left + p[i], top + p[i + 1], left + p[i + 2], top + p[i + 3], 1.0, 1)
    end for
end sub

sub drawClock(f as object, hour as integer, minute as integer, second as integer)
    drawDigit(f, hour \ 10, 3, 8)
    drawDigit(f, hour mod 10, 16, 8)
    drawDigit(f, minute \ 10, 39, 8)
    drawDigit(f, minute mod 10, 52, 8)
    drawStroke(f, 31.5, 12.5, 31.5, 12.5, 1.6, 2)
    drawStroke(f, 31.5, 19.5, 31.5, 19.5, 1.6, 2)
    for x = 0 to second
        plot(f, x + 2, 29, 2)
        plot(f, x + 2, 30, 2)
    end for
end sub

sub drawHeart(f as object, t as integer)
    ' lub-dub, then rest
    beat = t mod 12
    size = 11.2
    if beat = 0 or beat = 3 then size = 13.2
    if beat = 1 or beat = 4 then size = 12.2
    for y = 0 to gridRows() - 1
        for x = 0 to gridCols() - 1
            u = (x - 31.5) / size
            v = (19.0 - y) / size
            a = u * u + v * v - 1
            if a * a * a - u * u * v * v * v <= 0 then plot(f, x, y, 2)
        end for
    end for
end sub

sub drawWave(f as object, t as integer)
    for x = 0 to gridCols() - 1
        a = Int(17.5 + 11 * Sin(x * 0.175 + t * 0.25) + 0.5)
        b = Int(17.5 + 6 * Sin(x * 0.275 - t * 0.18) + 0.5)
        for k = 0 to 1
            plot(f, x, b + k, 2)
        end for
        for k = 0 to 2
            plot(f, x, a + k, 1)
        end for
    end for
end sub

sub drawRain(f as object, t as integer)
    for x = 0 to gridCols() - 1
        speed = 2 + (x * 7) mod 4
        head = ((t * speed) \ 3 + x * 29) mod 60
        for k = 0 to 6
            c = 1
            if k < 2 and x mod 7 = 3 then c = 2
            plot(f, x, head - k, c)
        end for
    end for
end sub

sub drawOrbit(f as object, t as integer)
    drawStroke(f, 31.5, 17.5, 31.5, 17.5, 7.5, 1)
    for k = 24 to 0 step -1
        angle = (t - k * 0.4) * 0.12
        x = 31.5 + 26 * Cos(angle)
        y = 17.5 + 14 * Sin(angle)
        if k = 0
            drawStroke(f, x, y, x, y, 2.2, 2)
        else
            drawStroke(f, x, y, x, y, 0.8, 1)
        end if
    end for
end sub
