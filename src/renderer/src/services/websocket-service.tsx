/* eslint-disable global-require */
/* eslint-disable @typescript-eslint/no-var-requires */
/* eslint-disable no-use-before-define */
import { Subject } from 'rxjs';
import { ModelInfo } from '@/context/live2d-config-context';
import { HistoryInfo } from '@/context/websocket-context';
import { ConfigFile } from '@/context/character-config-context';
import { toaster } from '@/components/ui/toaster';
import { AppearanceConversation, type ConversationMessage } from './appearance-conversation';
import { applyAppearanceAction, getRenderedAppearanceIds } from '@cubismsdksamples/lappappearancestudio';

export interface DisplayText {
  text: string;
  name: string;
  avatar: string;
}

export interface LlmModelStatus {
  selected: string;
  target: string | null;
  phase: 'loading' | 'ready' | 'error';
  ready: boolean;
  resident: boolean | null;
  error: string | null;
  contextLength: number | null;
  catalogError: string | null;
  runningError: string | null;
  selectionMissing: boolean;
  runningModels: { id: string; runtime: string; contextLength: number | null }[];
  models: {
    id: string;
    label: string;
    available: boolean;
    thinking: 'disabled' | 'default' | 'unsupported';
    tools: boolean;
    vision: boolean;
    configuredContextLength: number | null;
  }[];
}

interface BackgroundFile {
  name: string;
  url: string;
}

export interface AudioPayload {
  type: 'audio';
  audio?: string;
  volumes?: number[];
  slice_length?: number;
  display_text?: DisplayText;
  actions?: Actions;
}

export interface Message {
  id: string;
  content: string;
  role: "ai" | "human";
  timestamp: string;
  name?: string;
  avatar?: string;

  // Fields for different message types (make optional)
  type?: 'text' | 'tool_call_status'; // Add possible types, default to 'text' if omitted
  tool_id?: string; // Specific to tool calls
  tool_name?: string; // Specific to tool calls
  status?: 'running' | 'completed' | 'error'; // Specific to tool calls
  sources?: WebSource[];
}

export interface WebSource {
  id: number;
  title: string;
  url: string;
  domain: string;
  score?: number;
  published?: string;
  updated?: string;
}

export interface Actions {
  expressions?: string[] | number [];
  appearance?: string[];
  pictures?: string[];
  sounds?: string[];
}

export interface MessageEvent {
  selected?: string;
  tool_id: any;
  tool_name: any;
  name: any;
  status: any;
  content: string;
  timestamp: string;
  type: string;
  audio?: string;
  volumes?: number[];
  slice_length?: number;
  files?: BackgroundFile[];
  actions?: Actions;
  text?: string;
  model_info?: ModelInfo;
  conf_name?: string;
  conf_uid?: string;
  uids?: string[];
  messages?: Message[];
  history_uid?: string;
  success?: boolean;
  histories?: HistoryInfo[];
  configs?: ConfigFile[];
  message?: string;
  members?: string[];
  is_owner?: boolean;
  client_uid?: string;
  forwarded?: boolean;
  appearance_request_id?: string;
  onAppearancePlayback?: (playing: boolean) => void;
  display_text?: DisplayText;
  live2d_model?: string;
  browser_view?: {
    debuggerFullscreenUrl: string;
    debuggerUrl: string;
    pages: {
      id: string;
      url: string;
      faviconUrl: string;
      title: string;
      debuggerUrl: string;
      debuggerFullscreenUrl: string;
    }[];
    wsUrl: string;
    sessionId?: string;
  };
  sources?: WebSource[];
}

// Get translation function for error messages
const getTranslation = () => {
  try {
    const i18next = require('i18next').default;
    return i18next.t.bind(i18next);
  } catch (e) {
    // Fallback if i18next is not available
    return (key: string) => key;
  }
};

class WebSocketService {
  private static instance: WebSocketService;

  private ws: WebSocket | null = null;

  private appearance = new AppearanceConversation();
  private appearanceModelUrl?: string;
  private llmStatus?: LlmModelStatus;

  private messageSubject = new Subject<MessageEvent>();

  private stateSubject = new Subject<'CONNECTING' | 'OPEN' | 'CLOSING' | 'CLOSED'>();

  private currentState: 'CONNECTING' | 'OPEN' | 'CLOSING' | 'CLOSED' = 'CLOSED';

  static getInstance() {
    if (!WebSocketService.instance) {
      WebSocketService.instance = new WebSocketService();
    }
    return WebSocketService.instance;
  }

  private initializeConnection() {
    this.sendMessage({
      type: 'fetch-backgrounds',
    });
    this.sendMessage({
      type: 'fetch-configs',
    });
    this.sendMessage({
      type: 'fetch-history-list',
    });
    this.sendMessage({
      type: 'create-new-history',
    });
  }

  connect(url: string) {
    if (this.ws?.readyState === WebSocket.CONNECTING ||
        this.ws?.readyState === WebSocket.OPEN) {
      this.disconnect();
    }

    try {
      this.appearance.resetConnection();
      const socket = new WebSocket(url);
      this.ws = socket;
      this.llmStatus = undefined;
      this.currentState = 'CONNECTING';
      this.stateSubject.next('CONNECTING');

      socket.onopen = () => {
        if (this.ws !== socket) return;
        this.currentState = 'OPEN';
        this.stateSubject.next('OPEN');
        this.initializeConnection();
      };

      socket.onmessage = (event) => {
        if (this.ws !== socket) return;
        try {
          const message = JSON.parse(event.data);
          if (message.type === 'llm-models') this.llmStatus = message;
          if (message.type === 'appearance') return;
          if (message.type === 'audio' && Array.isArray(message.playback_appearance)) {
            if (!message.audio || message.forwarded) return;
            const actions: ConversationMessage[] = message.playback_appearance;
            message.onAppearancePlayback = this.appearance.bindPlayback(message, (playing) => {
              const seen = new Set<string>();
              for (const action of actions) {
                if (!action?.action_id || seen.has(action.action_id)) continue;
                seen.add(action.action_id);
                void this.appearance.receiveAction(action, (command, model, current) => (
                  playing ? applyAppearanceAction(command, model, this.appearanceModelUrl,
                    () => current() && this.ws === socket && socket.readyState === WebSocket.OPEN)
                    : Promise.resolve({ status: 'rejected', active_ids: getRenderedAppearanceIds() })
                ), getRenderedAppearanceIds).then(result => {
                  if (result && this.ws === socket && socket.readyState === WebSocket.OPEN) {
                    socket.send(JSON.stringify(result));
                  }
                }).catch(error => console.warn('Could not send appearance result', error));
              }
            });
            if (!message.onAppearancePlayback) return;
          }
          if (this.appearance.accept(message)) this.messageSubject.next(message);
        } catch (error) {
          console.error('Failed to parse WebSocket message:', error);
          toaster.create({
            title: `${getTranslation()('error.failedParseWebSocket')}: ${error}`,
            type: "error",
            duration: 2000,
          });
        }
      };

      socket.onclose = () => {
        if (this.ws !== socket) return;
        this.appearance.resetConnection();
        this.currentState = 'CLOSED';
        this.stateSubject.next('CLOSED');
      };

      socket.onerror = () => {
        if (this.ws !== socket) return;
        this.appearance.resetConnection();
        this.currentState = 'CLOSED';
        this.stateSubject.next('CLOSED');
      };
    } catch (error) {
      console.error('Failed to connect to WebSocket:', error);
      this.currentState = 'CLOSED';
      this.stateSubject.next('CLOSED');
    }
  }

  sendMessage(message: object) {
    const { type } = message as { type?: string };
    if (type && this.conversationBlocked() && ['text-input', 'ai-speak-signal', 'mic-audio-data',
      'mic-audio-end', 'raw-audio-data'].includes(type)) return;
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(this.appearance.outgoing(message)));
    } else {
      console.warn('WebSocket is not open. Unable to send message:', message);
      toaster.create({
        title: getTranslation()('error.websocketNotOpen'),
        type: 'error',
        duration: 2000,
      });
    }
  }

  conversationBlocked(): boolean {
    return !!this.llmStatus && (this.llmStatus.phase === 'loading' || !this.llmStatus.ready);
  }

  onMessage(callback: (message: MessageEvent) => void) {
    return this.messageSubject.subscribe(callback);
  }

  setAppearanceModelUrl(url?: string): void {
    this.appearanceModelUrl = url;
  }

  onStateChange(callback: (state: 'CONNECTING' | 'OPEN' | 'CLOSING' | 'CLOSED') => void) {
    return this.stateSubject.subscribe(callback);
  }

  disconnect() {
    this.ws?.close();
    this.ws = null;
    this.appearance.resetConnection();
  }

  getCurrentState() {
    return this.currentState;
  }
}

export const wsService = WebSocketService.getInstance();
