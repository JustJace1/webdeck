# Dot Art for Roku

Dot-matrix art on a 64×36 grid: clock, beating heart, waves, rain and an orbit.
It runs as a channel and as a screensaver. It is separate from webdeck.

## Install (sideload)

1. On the Roku remote press Home ×3, Up ×2, Right, Left, Right, Left, Right.
   Enable developer mode and set a password.
2. Zip the *contents* of `dotart/`:

   ```bash
   cd dotart && zip -r ../dotart.zip .
   ```

3. Open `http://<your-roku-ip>` on a computer on the same network, sign in as
   `rokudev`, upload `dotart.zip` and choose Install.

Left/Right changes the piece. OK toggles auto-cycling (every 15 seconds).

The drawing code is in `dotart/source/art.brs`. `make_images.py` regenerates the
icons and splash screen (needs Pillow).
