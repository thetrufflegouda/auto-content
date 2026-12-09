# Auto Content

[![Download for Windows](docs/downloads/windows.svg)](https://github.com/thetrufflegouda/auto-content/releases/latest/download/Auto-Content-Windows-x64-Portable.zip) [![Mac · Apple Silicon](docs/downloads/mac-apple-silicon.svg)](https://github.com/thetrufflegouda/auto-content/releases/latest/download/Auto-Content-macOS-arm64.pkg) [![Mac · Intel](docs/downloads/mac-intel.svg)](https://github.com/thetrufflegouda/auto-content/releases/latest/download/Auto-Content-macOS-x86_64.pkg)

## Screenshots

![Lyric Video editor with eight generated versions, a vertical lyric preview, and the footage, waveform, and lyric tracks](docs/screenshots/editor.png)

### Editor skins

![The same editor in Paper, Graphite, Olive and Coral, Safari, and Blush](docs/screenshots/skins.png)

## Install

Download the package for your computer from the [latest release](https://github.com/thetrufflegouda/auto-content/releases/latest).

- **Windows x64.** Extract the whole ZIP to a writable folder and open **Auto Content.exe** beside the **App** folder. First launch downloads and verifies the media and analysis dependencies. Install the Microsoft Edge WebView2 Evergreen Runtime and x64 Microsoft Visual C++ Redistributable if prompted. The ZIP includes the Auto Lyric Generator model.
- **macOS 14 or later.** In **Apple menu → About This Mac**, check whether you have an Apple chip or an Intel processor. Open the matching installer and then open **Auto Content** from **Applications**. The installer includes the transcription model.

After setup, editing, transcription, and export run locally. To update on Windows, close the app, extract the new ZIP into a fresh folder, and copy **Data** from the previous folder. On macOS, run the new installer. The app keeps its local data under `~/Library/Application Support/Auto Content`.

## Make a lyric video

1. Choose **New project → Lyric Video**. Add a song, pick footage, and mark **In** and **Out** on the waveform. Choose **Create 8 versions**.
2. Double-click a card in **Versions** to open that edit. All versions share the song range and lyric timing. Each version has its own cuts, look, and Clips library. Choose **Add version** to make another batch from different footage.
3. Use **Lyrics** to correct words and timing. Drag word edges on the timeline, or choose **Paste Lyrics** to supply your text. **Draw lines** lets you mark lines by hand. In **Record placement**, hold **T** for the length of each word and release it before the next one.
4. Under **Style**, choose **Browse Styles** to apply a look. Use **Edit lyric box** to position it, or **Reset box** to center it. Right-click a word and choose **Separate style** to adjust it individually.

![Browse Styles showing built-in looks and their lyric previews](docs/screenshots/styles.png)

## Edit a basic video

1. Choose **New project → Basic Video**. Add a video or a voiceover under **Main Audio/Video**, or drag footage from **Clips** onto **Main Video** and **B-roll**. B-roll covers Main Video while its audio plays through. Right-click a B-roll clip to unmute its own sound.
2. Import audio into **Clips** and drag it onto **Main audio** or **Music bed**. Move or trim it on the timeline. Right-click a music clip and choose **Beat Detect** to add beat markers that edits can snap to.
3. Right-click a clip on **Main audio** and choose **Transcribe audio**. For a synced screen recording, right-click a clip on **B-roll** and choose **Make cutaways**. The app uses speech cues and picture changes to make editable cuts.
4. To generate B-roll from separate clips, use **Add section** at the playhead. Put footage or selects in the matching Clips categories, then choose **Generate B-roll**. For a shorter excerpt of a source clip, open it in **Clip View**, mark source In and Out, and choose **Add select**.
5. In **Captions**, add a title and choose it to edit its text or timing. **Start here** and **End here** set its edges at the playhead. The time ruler shows each title’s span.
6. Focus the timeline and press **Alt+Delete** on Windows or **Option+Delete** on Mac to ripple delete. This also shifts B-roll and linked captions. Ordinary **Delete** leaves a gap.

![Basic Video with Dunes, Coast, and City clip categories, two Coast selects, the labeled Coast section marker, and six generated B-roll cuts above the captions track](docs/screenshots/basic-video.png)

## Edit, save, and export

- Press **Space** to play or pause. Scroll over the timeline to zoom. Hold **Shift** while scrolling to pan. Use **1** for Move, **2** for Roll, **3** for Slip, **4** for Slide, and **5** to split.
- Use **Save project** to save an `.acproject` with its edits and linked media paths. If clips move, use **Link Media** to locate them.
- Choose **Export MP4** to save the active edit, or **Batch Export** to select multiple versions. The editor exports the marked range. Use the vertical preview guides to check where platform controls may cover captions.
