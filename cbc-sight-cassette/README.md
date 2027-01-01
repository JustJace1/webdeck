# CBC Sight Cassette

A cassette that shows a CBC Optics cannon sight on a
[Vista](https://modrinth.com/mod/vista_tv) TV, crosshair included. Minecraft 1.21.1, NeoForge. Needs Create, Create Big
Cannons, CBC Optics and Vista, and goes on both client and server.

1. Craft a Sight Cassette from a Vista cassette and a CBC Optics sight linker (no pattern). It is in the CBC Optics tab.
2. Put a sight on the cannon and assemble it.
3. Right-click the assembled cannon, or its mount, with the cassette.
4. Put the cassette in a powered TV.

The link belongs to the cannon mount, so it still works after the cannon is taken apart and reassembled. A cannon on a
carriage has to be linked again after that. While the cannon is apart the TV shows static.

Tested with Create 6.0.10, Create Big Cannons 5.11.7, CBC Optics 0.2.2 and Vista 7.2.1.

`./gradlew build` puts the jar in `build/libs`. `./gradlew runGameTestServer` runs the in-game tests, and
`./gradlew runClientCheck` compares the TV with CBC Optics' own view in a real client.

`libs/` holds CBC Optics 0.2.2 by LeMemz (CC0), used only for building.
