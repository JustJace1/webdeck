sub Main()
    showScene("MainScene")
end sub

sub RunScreenSaver()
    showScene("SaverScene")
end sub

sub showScene(name as string)
    screen = CreateObject("roSGScreen")
    port = CreateObject("roMessagePort")
    screen.setMessagePort(port)
    screen.CreateScene(name)
    screen.show()
    while true
        msg = wait(0, port)
        if type(msg) = "roSGScreenEvent" and msg.isScreenClosed() then return
    end while
end sub
