import type { AppearanceResult } from '@cubismsdksamples/lappappearancestudio';

const scopeFields = ['conversation_id', 'turn_id', 'model_id', 'speaker_id'] as const;
type ScopeField = typeof scopeFields[number];

export interface ConversationMessage extends Partial<Record<ScopeField, string>> {
  type: string;
  text?: string;
  appearance_request_id?: string;
  client_uid?: string;
  conf_uid?: string;
  forwarded?: boolean;
  action_id?: string;
  requested_action?: string;
}

type ActionScope = Record<ScopeField, string> & { action_id: string; requested_action: string };

/** Limits renderer actions to the turn this connection initiated. */
export class AppearanceConversation {
  private sequence = 0;
  private clientUid?: string;
  private confUid?: string;
  private requestId?: string;
  private started = false;
  private playbackClaimed = false;
  private scope?: ConversationMessage;
  private readonly results = new Map<string, { action: string; result: Promise<AppearanceResult> }>();

  private invalidate(): void {
    this.requestId = undefined;
    this.started = false;
    this.playbackClaimed = false;
    this.scope = undefined;
    this.results.clear();
  }

  public resetConnection(): void {
    this.invalidate();
    this.clientUid = undefined;
    this.confUid = undefined;
  }

  public outgoing(message: object): object {
    if (!('type' in message)) return message;

    switch (message.type) {
      case 'text-input':
      case 'mic-audio-end':
      case 'ai-speak-signal':
        this.invalidate();
        this.requestId = String(++this.sequence);
        return { ...message, appearance_request_id: this.requestId, appearance_feedback: true, playback_appearance: true };
      case 'interrupt-signal':
      case 'switch-config':
      case 'fetch-and-set-history':
      case 'create-new-history':
      case 'delete-history':
        this.invalidate();
        break;
    }
    return message;
  }

  public accept(message: ConversationMessage): boolean {
    const matches = this.requestId !== undefined && this.clientUid !== undefined
      && this.confUid !== undefined && message.appearance_request_id === this.requestId
      && message.client_uid === this.clientUid && message.conf_uid === this.confUid
      && !message.forwarded;

    switch (message.type) {
      case 'set-model-and-conf':
        this.invalidate();
        if (message.client_uid) this.clientUid = message.client_uid;
        this.confUid = message.conf_uid;
        break;
      case 'interrupt-signal':
      case 'config-switched':
      case 'history-data':
      case 'new-history-created':
      case 'error':
        this.invalidate();
        break;
      case 'control':
        if (message.text === 'conversation-chain-start' && matches) {
          this.started = true;
          this.scope ??= message;
        }
        if (message.text === 'interrupt') this.invalidate();
        break;
      case 'appearance-turn-end':
        if (matches && scopeFields.every((field) => this.scope?.[field] === message[field])) this.invalidate();
        return false;
      case 'appearance':
        return matches && this.started && (!!message.action_id || !this.scope?.turn_id);
    }
    return true;
  }

  public bindPlayback(packet: ConversationMessage, settle: (playing: boolean) => void) {
    const scope = this.scope;
    if (!scope || !this.started || this.playbackClaimed || packet.forwarded
        || !scope.turn_id || scopeFields.some(field => packet[field] !== scope[field])
        || packet.appearance_request_id !== this.requestId
        || packet.client_uid !== this.clientUid || packet.conf_uid !== this.confUid) return undefined;
    this.playbackClaimed = true;
    let settled = false;
    return (playing: boolean) => {
      if (settled || scope !== this.scope) return;
      settled = true;
      settle(playing);
    };
  }

  public async receiveAction(
    message: ConversationMessage,
    apply: (action: string, model: string, isCurrent: () => boolean) => Promise<AppearanceResult>,
    activeIds: () => AppearanceResult['active_ids'],
  ): Promise<object | undefined> {
    const fields = [...scopeFields, 'action_id', 'requested_action'] as const;
    if (fields.some((field) => typeof message[field] !== 'string' || !message[field])) return undefined;
    const action = message as ConversationMessage & ActionScope;
    const scope = this.scope;
    const isCurrent = () => !!scope && this.scope === scope && this.accept(message)
      && scopeFields.every((field) => scope[field] === action[field]);
    const failure = (status: AppearanceResult['status']): AppearanceResult => ({ status, active_ids: activeIds() });

    let outcome: AppearanceResult;
    if (message.forwarded || action.speaker_id !== this.clientUid || message.client_uid !== this.clientUid) {
      outcome = failure('rejected');
    } else if (!scope || !this.accept(message) || scope.turn_id !== action.turn_id
      || scope.conversation_id !== action.conversation_id) {
      outcome = failure('stale_turn');
    } else if (scope.model_id !== action.model_id) {
      outcome = failure('model_mismatch');
    } else {
      let existing = this.results.get(action.action_id);
      if (!existing) {
        existing = {
          action: action.requested_action,
          result: apply(action.requested_action, action.model_id, isCurrent).catch(() => failure('rejected')),
        };
        this.results.set(action.action_id, existing);
      }
      outcome = existing.action === action.requested_action ? await existing.result : failure('rejected');
      if (!isCurrent()) outcome = failure('stale_turn');
    }
    return {
      type: 'appearance-result',
      request_id: action.action_id,
      ...Object.fromEntries(fields.map((field) => [field, action[field]])),
      ...outcome,
    };
  }
}
