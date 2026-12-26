sub init()
    m.colors = ["0x000000FF", "0xF2F2F2FF", "0xE0242BFF"]
    m.nodes = []
    m.shown = []
    group = m.top.findNode("dots")
    for y = 0 to gridRows() - 1
        for x = 0 to gridCols() - 1
            dot = group.createChild("Poster")
            dot.uri = "pkg:/images/dot.png"
            dot.width = 24
            dot.height = 24
            dot.translation = [x * 30 + 3, y * 30 + 3]
            dot.visible = false
            m.nodes.push(dot)
            m.shown.push(0)
        end for
    end for
    m.t = 0
    m.tick = m.top.findNode("tick")
    m.tick.observeField("fire", "onTick")
    m.tick.control = "start"
    render()
end sub

sub onTick()
    m.t = m.t + 1
    ' 150 ticks = 15 seconds per piece
    if m.top.autoCycle and m.t mod 150 = 0
        m.top.piece = (m.top.piece + 1) mod pieceNames().count()
    else
        render()
    end if
end sub

sub render()
    if m.nodes = invalid then return
    now = CreateObject("roDateTime")
    now.toLocalTime()
    frame = drawPiece(pieceNames()[m.top.piece], m.t, now.getHours(), now.getMinutes(), now.getSeconds())
    for i = 0 to frame.count() - 1
        if frame[i] <> m.shown[i]
            if frame[i] > 0 then m.nodes[i].blendColor = m.colors[frame[i]]
            m.nodes[i].visible = frame[i] > 0
            m.shown[i] = frame[i]
        end if
    end for
end sub
