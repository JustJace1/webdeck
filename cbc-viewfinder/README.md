# CBC Viewfinder

A small add-on that lets [Create Big Cannons](https://modrinth.com/mod/create-big-cannons) cannons carry a
[Vista](https://modrinth.com/mod/vista_tv) viewfinder. Minecraft 1.21.1, NeoForge. Install it on both client and server.

It adds no blocks:

1. Build the cannon on its mount and put a normal viewfinder on top of the cannon. The sides, the underside and the
   mount itself also work.
2. Assemble the cannon. The viewfinder locks and turns with the cannon. If you never turned it, it aims down the barrel.
3. Right-click it to look through it, or link it to a TV with a hollow cassette before assembling. The TV picture follows the cannon as it turns.
4. The red reticle marks the spot in line with the barrel. Shots still drop with distance, so aim higher for far targets.
   Turn it off under Mods > CBC Viewfinder > Config.

If you turn or lock the viewfinder before assembling, it keeps your aim.

Tested with Create 6.0.10, Create Big Cannons 5.11.7, Vista 7.2.1 and Moonlight 3.9.14.

## Building

`./gradlew build` puts the jar in `build/libs`. `./gradlew runGameTestServer` runs the in-game tests, and
`./gradlew runClientCheck` looks through a viewfinder in a real client.

## Resource pack

`resourcepack/` puts a reticle in the centre of every Vista viewfinder and live TV picture, on a cannon or not. Zip its
contents to use it, and turn the mod's own reticle off so you don't see two.
