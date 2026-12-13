// Isolate multi-megabyte report compression from the full checkpoint's zlib queue.
import {parentPort, workerData} from 'node:worker_threads';
import {gzipSync} from 'node:zlib';

const compressed = gzipSync(workerData, {level: 1});
parentPort.postMessage(compressed, [compressed.buffer]);
