import { useCallback } from 'react';
import { useAiState } from '@/context/ai-state-context';
import { useChatHistory } from '@/context/chat-history-context';
import { audioTaskQueue } from '@/utils/task-queue';
import { useSubtitle } from '@/context/subtitle-context';
import { wsService } from '@/services/websocket-service';
import { logger } from '@/utils/logger';
import { stopCurrentAudioAndLipSync } from './use-audio-task';

export const useInterrupt = () => {
  const { getAiState, setAiState } = useAiState();
  const { fullResponse, clearResponse } = useChatHistory();
  const { subtitleText, setSubtitleText } = useSubtitle();

  const interrupt = useCallback((sendSignal = true) => {
    // Read the live state: this is also called from WebSocket/IPC callbacks that may hold an old render.
    if (getAiState() !== 'thinking-speaking') return;
    logger.log('Interrupting conversation chain');

    stopCurrentAudioAndLipSync();
    audioTaskQueue.clearQueue();
    setAiState('interrupted');

    if (sendSignal) {
      wsService.sendMessage({
        type: 'interrupt-signal',
        text: fullResponse,
      });
    }

    clearResponse();

    if (subtitleText === 'Thinking...') {
      setSubtitleText('');
    }
  }, [getAiState, setAiState, fullResponse, clearResponse, subtitleText, setSubtitleText]);

  return { interrupt };
};
