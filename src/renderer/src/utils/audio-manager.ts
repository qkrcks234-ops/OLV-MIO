/* eslint-disable no-underscore-dangle */
import { logger } from './logger';

/**
 * Global audio manager for handling audio playback and interruption.
 * Ensures every component shares the same audio reference.
 */
class AudioManager {
  private currentAudio: HTMLAudioElement | null = null;

  private currentModel: any | null = null;

  setCurrentAudio(audio: HTMLAudioElement, model: any) {
    this.currentAudio = audio;
    this.currentModel = model;
  }

  /** Stop current audio playback and Live2D lip sync. */
  stopCurrentAudioAndLipSync() {
    const audio = this.currentAudio;
    if (!audio) return;

    const model = this.currentModel;
    // Clear references first so event handlers fired by the stop below see the audio as stale.
    this.currentAudio = null;
    this.currentModel = null;

    // Setting src to '' makes the element fire 'error', which settles the pending playback task.
    audio.pause();
    audio.src = '';
    audio.load();

    const wavHandler = model?._wavFileHandler;
    if (wavHandler) {
      try {
        // Releasing PCM data stops RMS calculation in update(); reset the rest as a fallback.
        wavHandler.releasePcmData();
        wavHandler._lastRms = 0.0;
        wavHandler._sampleOffset = 0;
        wavHandler._userTimeSeconds = 0.0;
      } catch (e) {
        console.error('[AudioManager] Error stopping/resetting wavFileHandler:', e);
      }
    }
    logger.log('[AudioManager] Stopped current audio and lip sync');
  }

  /** Clear the current audio reference (called when audio ends naturally). */
  clearCurrentAudio(audio: HTMLAudioElement) {
    if (this.currentAudio === audio) {
      this.currentAudio = null;
      this.currentModel = null;
    }
  }

  hasCurrentAudio(): boolean {
    return this.currentAudio !== null;
  }

  isCurrentAudio(audio: HTMLAudioElement): boolean {
    return this.currentAudio === audio;
  }
}

export const audioManager = new AudioManager();
