export const SDK_VERSION: "1.0.0";

export interface Point { x: number; y: number }
export interface Landmark extends Point { z: number }
export type Handedness = "Left" | "Right" | "Unknown";

export interface HandPointer {
  handedness: Handedness;
  /** Index PIP (landmark 6). Coordinates reference the unmirrored source. */
  origin: Point;
  /** Index fingertip (landmark 8). */
  tip: Point;
  /** Unit vector in normalized image coordinates from origin through tip. */
  direction: Point;
  /** Geometric pose score in [0, 1]. */
  score: number;
}

export interface DetectedHand {
  handedness: Handedness;
  handednessScore: number;
  /** 21 MediaPipe landmarks in their original order. */
  landmarks: Landmark[];
  pointer: HandPointer | null;
}

export interface HandFrame {
  timestampMs: number;
  hands: DetectedHand[];
  /** Selected active hand, or null in the absence of a valid pointing pose. */
  pointer: HandPointer | null;
}

export interface HandTracker {
  detect(source: HTMLVideoElement | HTMLImageElement | HTMLCanvasElement | OffscreenCanvas
    | ImageBitmap | VideoFrame | ImageData, timestampMs?: number): HandFrame;
  close(): void;
}

export function createHandPointer(options?: { assetBaseUrl?: string | URL }): Promise<HandTracker>;

export interface TargetBox extends Point {
  id: string | number;
  width: number;
  height: number;
}

export function matchTargets<T extends TargetBox>(
  pointer: HandPointer | null,
  targets: readonly T[],
  options?: { maxRayDistance?: number }
): { id: T["id"]; target: T; method: "tip" | "ray"; distance: number } | null;
