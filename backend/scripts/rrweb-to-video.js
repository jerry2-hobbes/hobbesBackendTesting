#!/usr/bin/env node
/**
 * Custom rrweb to video converter.
 *
 * Unlike rrvideo which pipes frames directly to ffmpeg (causing deadlocks),
 * this script:
 * 1. Captures frames to files
 * 2. Reports progress to stdout
 * 3. Runs ffmpeg separately after capture
 *
 * Usage: node rrweb-to-video.js --input events.json --output video.mp4 [--fps 15]
 */

const fs = require('fs');
const path = require('path');
const { execSync, spawn } = require('child_process');

// Find puppeteer - may be installed globally as rrvideo dependency
let puppeteer;
try {
    puppeteer = require('puppeteer');
} catch (e) {
    try {
        const npmRoot = execSync('npm root -g', { encoding: 'utf8' }).trim();
        puppeteer = require(path.join(npmRoot, 'puppeteer'));
    } catch (e2) {
        console.error(`ERROR:Cannot find puppeteer: ${e2.message}`);
        process.exit(1);
    }
}

// Parse arguments
const args = process.argv.slice(2);
let inputFile = null;
let outputFile = null;
let fps = 15;
let width = 1920;
let height = 1080;

for (let i = 0; i < args.length; i++) {
    if (args[i] === '--input' && args[i + 1]) inputFile = args[++i];
    else if (args[i] === '--output' && args[i + 1]) outputFile = args[++i];
    else if (args[i] === '--fps' && args[i + 1]) fps = parseInt(args[++i], 10);
    else if (args[i] === '--width' && args[i + 1]) width = parseInt(args[++i], 10);
    else if (args[i] === '--height' && args[i + 1]) height = parseInt(args[++i], 10);
}

if (!inputFile || !outputFile) {
    console.error('Usage: rrweb-to-video.js --input <events.json> --output <video.mp4> [--fps 15]');
    process.exit(1);
}

// Read and parse events
let events;
try {
    const json = fs.readFileSync(inputFile, 'utf8');
    events = JSON.parse(json);
    console.log(`EVENTS:${events.length}`);
} catch (err) {
    console.error(`ERROR:Failed to read events: ${err.message}`);
    process.exit(1);
}

// Calculate duration from events
const firstTimestamp = events[0]?.timestamp || 0;
const lastTimestamp = events[events.length - 1]?.timestamp || 0;
const durationMs = lastTimestamp - firstTimestamp;
const durationSec = durationMs / 1000;
const totalFrames = Math.ceil(durationSec * fps);

console.log(`DURATION:${durationMs}`);
console.log(`FRAMES:${totalFrames}`);
console.log(`PROGRESS:0:Starting capture`);

// Create temp directory for frames
const tempDir = fs.mkdtempSync(path.join(require('os').tmpdir(), 'rrweb-frames-'));
console.log(`TEMPDIR:${tempDir}`);

// HTML template with rrweb-player
const htmlTemplate = `
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <title>rrweb replay</title>
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/rrweb-player@latest/dist/style.css">
    <style>
        body { margin: 0; padding: 0; overflow: hidden; }
        .rr-player { width: 100vw !important; height: 100vh !important; }
        .rr-player__frame { width: 100% !important; height: 100% !important; }
    </style>
</head>
<body>
    <script src="https://cdn.jsdelivr.net/npm/rrweb-player@latest/dist/index.js"></script>
    <script>
        window.initPlayer = function(events) {
            const player = new rrwebPlayer({
                target: document.body,
                props: {
                    events: events,
                    width: ${width},
                    height: ${height},
                    autoPlay: false,
                    showController: false,
                    skipInactive: false,
                }
            });
            window.player = player;
            return player;
        };

        window.seekTo = function(timeOffset) {
            if (window.player && window.player.goto) {
                window.player.goto(timeOffset);
            }
        };

        window.getPlayerState = function() {
            return window.player ? 'ready' : 'not-ready';
        };
    </script>
</body>
</html>
`;

async function captureFrames() {
    const browser = await puppeteer.launch({
        headless: 'new',
        args: [
            '--no-sandbox',
            '--disable-setuid-sandbox',
            '--disable-dev-shm-usage',
            '--disable-gpu',
            '--disable-web-security',
        ],
        defaultViewport: { width, height },
    });

    const page = await browser.newPage();

    // Set up the page with rrweb-player
    await page.setContent(htmlTemplate);

    // Wait for rrweb-player script to load
    await page.waitForFunction(() => typeof rrwebPlayer !== 'undefined', { timeout: 30000 });

    // Initialize player with events
    await page.evaluate((evts) => {
        window.initPlayer(evts);
    }, events);

    // Wait for player to be ready
    await page.waitForFunction(() => window.getPlayerState() === 'ready', { timeout: 10000 });
    await new Promise(r => setTimeout(r, 1000)); // Extra wait for rendering

    console.log(`PROGRESS:1:Player initialized, starting frame capture`);

    // Capture frames
    const frameInterval = 1000 / fps; // ms per frame
    let lastProgressLog = 0;

    for (let frameNum = 0; frameNum < totalFrames; frameNum++) {
        const timeOffset = frameNum * frameInterval;

        // Seek to position
        await page.evaluate((offset) => {
            window.seekTo(offset);
        }, timeOffset);

        // Small delay for rendering
        await new Promise(r => setTimeout(r, 50));

        // Capture screenshot
        const framePath = path.join(tempDir, `frame_${String(frameNum).padStart(6, '0')}.png`);
        await page.screenshot({ path: framePath, type: 'png' });

        // Progress update every 5%
        const progress = Math.floor((frameNum / totalFrames) * 100);
        if (progress >= lastProgressLog + 5) {
            console.log(`PROGRESS:${progress}:Captured frame ${frameNum}/${totalFrames}`);
            lastProgressLog = progress;
        }
    }

    await browser.close();
    console.log(`PROGRESS:95:Frame capture complete, encoding video`);

    return tempDir;
}

async function encodeVideo(framesDir) {
    return new Promise((resolve, reject) => {
        const ffmpegArgs = [
            '-y',
            '-framerate', String(fps),
            '-i', path.join(framesDir, 'frame_%06d.png'),
            '-c:v', 'libx264',
            '-preset', 'fast',
            '-crf', '23',
            '-pix_fmt', 'yuv420p',
            '-movflags', '+faststart',
            outputFile
        ];

        console.log(`FFMPEG:ffmpeg ${ffmpegArgs.join(' ')}`);

        const ffmpeg = spawn('ffmpeg', ffmpegArgs, { stdio: ['pipe', 'pipe', 'pipe'] });

        let stderr = '';
        ffmpeg.stderr.on('data', (data) => {
            stderr += data.toString();
        });

        ffmpeg.on('close', (code) => {
            if (code === 0) {
                console.log(`PROGRESS:100:Video encoding complete`);
                resolve();
            } else {
                reject(new Error(`ffmpeg exited with code ${code}: ${stderr}`));
            }
        });

        ffmpeg.on('error', (err) => {
            reject(err);
        });
    });
}

async function cleanup(framesDir) {
    try {
        const files = fs.readdirSync(framesDir);
        for (const file of files) {
            fs.unlinkSync(path.join(framesDir, file));
        }
        fs.rmdirSync(framesDir);
        console.log(`CLEANUP:Removed ${files.length} temp files`);
    } catch (err) {
        console.error(`CLEANUP_ERROR:${err.message}`);
    }
}

async function main() {
    let framesDir = null;
    try {
        framesDir = await captureFrames();
        await encodeVideo(framesDir);
        console.log(`SUCCESS:${outputFile}`);
    } catch (err) {
        console.error(`ERROR:${err.message}`);
        process.exit(1);
    } finally {
        if (framesDir) {
            await cleanup(framesDir);
        }
    }
}

main();
