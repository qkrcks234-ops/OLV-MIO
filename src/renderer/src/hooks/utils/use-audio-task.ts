/* eslint-disable no-underscore-dangle */
import { useRef, useEffect, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { useAiState } from '@/context/ai-state-context';
import { useSubtitle } from '@/context/subtitle-context';
import { useChatHistory } from '@/context/chat-history-context';
import { audioTaskQueue } from '@/utils/task-queue';
import { audioManager } from '@/utils/audio-manager';
import { logger } from '@/utils/logger';
import { toaster } from '@/components/ui/toaster';
import { wsService, DisplayText } from '@/services/websocket-service';
import { useLive2DExpression } from '@/hooks/canvas/use-live2d-expression';
import * as LAppDefine from '../../../WebSDK/src/lappdefine';

/** Lip sync sensitivity: measured RMS is multiplied by this and clamped to LIP_SYNC_MAX_RMS. */
const LIP_SYNC_SCALE = 2.0;
const LIP_SYNC_MAX_RMS = 2.0;

export interface AudioTaskOptions {
  audioBase64: string
  volumes: number[]
  sliceLength: number
  displayText?: DisplayText | null
  expressions?: string[] | number[] | null
  speaker_uid?: string
  forwarded?: boolean
}

function base64ToArrayBuffer(base64: string): ArrayBuffer {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes.buffer;
}

/**
 * Stop current audio playback and lip sync.
 * Plain function (not a hook) so callers don't need to mount useAudioTask just to stop audio.
 */
export const stopCurrentAudioAndLipSync = (): void => {
  audioManager.stopCurrentAudioAndLipSync();
};

/**
 * Queues audio playback tasks with Live2D lip sync.
 */
export const useAudioTask = () => {
  const { t } = useTranslation();
  const { getAiState } = useAiState();
  const { setSubtitleText } = useSubtitle();
  const { appendResponse, appendAIMessage } = useChatHistory();
  const { setExpression } = useLive2DExpression();

  // Latest callbacks, read when a queued task actually runs.
  const depsRef = useRef({ setSubtitleText, appendResponse, appendAIMessage, setExpression, t });
  depsRef.current = { setSubtitleText, appendResponse, appendAIMessage, setExpression, t };

  const handleAudioPlayback = useCallback((options: AudioTaskOptions): Promise<void> => new Promise((resolve) => {
    const deps = depsRef.current;

    if (getAiState() === 'interrupted') {
      logger.warn('Audio playback blocked by interruption state.');
      resolve();
      return;
    }

    const { audioBase64, displayText, expressions, forwarded } = options;

    if (displayText) {
      deps.appendResponse(displayText.text);
      deps.appendAIMessage(displayText.text, displayText.name, displayText.avatar);
      if (audioBase64) {
        deps.setSubtitleText(displayText.text);
      }
      if (!forwarded) {
        wsService.sendMessage({
          type: 'audio-play-start',
          display_text: displayText,
          forwarded: true,
        });
      }
    }

    if (!audioBase64) {
      resolve();
      return;
    }

    let objectUrl: string | null = null;
    try {
      const model = (window as any).getLive2DManager?.()?.getModel(0);
      if (!model) {
        console.error('Live2D model not found at index 0');
        resolve();
        return;
      }

      const lappAdapter = (window as any).getLAppAdapter?.();
      if (lappAdapter && expressions?.[0] !== undefined) {
        deps.setExpression(expressions[0], lappAdapter);
      }

      model.startRandomMotion('Talk', LAppDefine.PriorityNormal);

      // Decode base64 once; the same bytes feed both the <audio> element and the lip sync analyser.
      const wavBytes = base64ToArrayBuffer(audioBase64);
      objectUrl = URL.createObjectURL(new Blob([wavBytes], { type: 'audio/wav' }));
      const audio = new Audio(objectUrl);

      audioManager.setCurrentAudio(audio, model);
      let isFinished = false;

      const cleanup = () => {
        audioManager.clearCurrentAudio(audio);
        if (objectUrl) {
          URL.revokeObjectURL(objectUrl);
          objectUrl = null;
        }
        if (!isFinished) {
          isFinished = true;
          resolve();
        }
      };

      audio.addEventListener('canplaythrough', () => {
        if (getAiState() === 'interrupted' || !audioManager.isCurrentAudio(audio)) {
          logger.warn('Audio playback cancelled due to interruption or audio was stopped');
          cleanup();
          return;
        }

        audio.play().catch((err) => {
          console.error('Audio play error:', err);
          cleanup();
        });

        const wavHandler = model._wavFileHandler;
        if (wavHandler) {
          wavHandler.setRmsScale?.(LIP_SYNC_SCALE, LIP_SYNC_MAX_RMS);
          wavHandler.start(wavBytes);
        }
      }, { once: true });

      audio.addEventListener('ended', cleanup);
      audio.addEventListener('abort', cleanup);
      audio.addEventListener('error', (error) => {
        // Also fires when audioManager stops playback by clearing src.
        if (audioManager.isCurrentAudio(audio)) {
          console.error('Audio playback error:', error);
        }
        cleanup();
      });

      audio.load();
    } catch (error) {
      console.error('Audio playback setup error:', error);
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      toaster.create({
        title: `${deps.t('error.audioPlayback')}: ${error}`,
        type: 'error',
        duration: 2000,
      });
      resolve();
    }
  }), [getAiState]);

  const addAudioTask = useCallback((options: AudioTaskOptions) => {
    if (getAiState() === 'interrupted') {
      logger.log('Skipping audio task due to interrupted state');
      return;
    }
    audioTaskQueue.addTask(() => handleAudioPlayback(options));
  }, [getAiState, handleAudioPlayback]);

  return { addAudioTask, stopCurrentAudioAndLipSync };
};

/**
 * Tells the backend when the frontend has finished playing everything it synthesized.
 * Mount exactly once (in WebSocketHandler); mounting it more than once sends duplicate
 * "frontend-playback-complete" messages.
 */
export const useAudioPlaybackCompletion = () => {
  const { backendSynthComplete, setBackendSynthComplete } = useAiState();

  useEffect(() => {
    if (!backendSynthComplete) return undefined;
    let cancelled = false;

    audioTaskQueue.waitForCompletion().then(() => {
      if (cancelled) return;
      stopCurrentAudioAndLipSync();
      wsService.sendMessage({ type: 'frontend-playback-complete' });
      setBackendSynthComplete(false);
    });

    return () => {
      cancelled = true;
    };
  }, [backendSynthComplete, setBackendSynthComplete]);
};
