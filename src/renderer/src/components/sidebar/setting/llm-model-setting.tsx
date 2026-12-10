import { useCallback, useEffect, useState } from 'react';
import { Button, createListCollection, Text } from '@chakra-ui/react';
import { useWebSocket } from '@/context/websocket-context';
import { SelectField } from './common';

const endpoint = '/api/mio/llm-models';
const desktopRenderer = window.location.protocol === 'file:';
const desktopDevSockets = ['ws://127.0.0.1:12394/client-ws', 'ws://localhost:12394/client-ws'];

async function requestModels(refresh: boolean, model?: string, signal?: AbortSignal) {
  if (desktopRenderer) {
    const ipc = window.electron?.ipcRenderer;
    if (!ipc) throw new Error('Desktop model settings bridge is unavailable');
    return ipc.invoke('mio:llm-models', refresh, model);
  }
  const response = await fetch(refresh ? `${endpoint}?refresh=true` : endpoint, {
    signal,
    ...(model === undefined ? {} : {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model }),
    }),
  });
  return { ok: response.ok, data: await response.json() };
}

export function LlmModelSetting({ active }: { active: boolean }) {
  const { llmModels, wsState, wsUrl } = useWebSocket();
  const [pending, setPending] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshError, setRefreshError] = useState('');
  const [requestError, setRequestError] = useState('');
  const supportedConnection = !desktopRenderer || desktopDevSockets.includes(wsUrl);
  const enabled = supportedConnection && !!llmModels && wsState === 'OPEN';
  const refresh = useCallback(async (force = false, signal?: AbortSignal) => {
    try {
      const response = await requestModels(force, undefined, signal);
      if (!response.ok) throw new Error();
      if (!signal?.aborted) setRefreshError('');
    } catch {
      if (!signal?.aborted) setRefreshError('개발 서버에서 모델 목록을 가져오지 못했어요.');
    }
  }, []);

  useEffect(() => {
    if (!active || !enabled) return;
    const abort = new AbortController();
    const poll = () => void refresh(false, abort.signal);
    poll();
    const timer = window.setInterval(poll, 5000);
    window.addEventListener('focus', poll);
    return () => {
      abort.abort();
      window.clearInterval(timer);
      window.removeEventListener('focus', poll);
    };
  }, [active, enabled, refresh]);
  useEffect(() => {
    setRequestError('');
  }, [llmModels?.selected, llmModels?.phase]);

  if (!enabled || !llmModels) return null;
  const status = llmModels;
  const selected = status.models.find(model => model.id === status.selected);
  const label = (id: string) => status.models.find(model => model.id === id)?.label ?? id;
  const collection = createListCollection<{ value: string; label: string; disabled?: boolean }>({
    items: status.models.map(model => ({
      value: model.id,
      label: model.label + (model.available ? '' : ' (개발용 8192 태그 필요)'),
      disabled: !model.available,
    })),
  });
  const select = async ([model]: string[]) => {
    if (!model || pending || status.phase === 'loading') return;
    setPending(true);
    setRequestError('');
    try {
      const response = await requestModels(false, model);
      if (!response.ok) {
        const error = response.data;
        setRequestError(typeof error.detail === 'string' ? error.detail : '모델 전환 요청에 실패했어요.');
      }
    } catch {
      setRequestError('모델 전환 요청을 보내지 못했어요.');
    } finally {
      setPending(false);
    }
  };
  const loading = pending || status.phase === 'loading';
  let message = status.resident ? '모델 로딩 완료' : '선택됨 · 다음 대화에서 로드';
  if (loading) message = `${status.target ? label(status.target) : '모델'} 전환 중 · 진행 중인 대화가 끝나면 전환해요.`;
  else if (status.selectionMissing) message = '선택된 모델이 설치된 로컬 대화 목록에 없어요. 다른 모델을 선택해 주세요.';
  else if (status.runningError) message = status.runningError;
  else if (status.error) message = status.error;
  return <>
    <SelectField
      label="LLM 모델"
      collection={collection}
      value={selected ? [selected.id] : []}
      placeholder="모델 선택"
      disabled={loading || !!status.catalogError || !!refreshError || !status.models.length}
      onChange={select}
    />
    <Button size="sm" alignSelf="flex-start" disabled={loading || refreshing} onClick={async () => {
      setRefreshing(true);
      await refresh(true);
      setRefreshing(false);
    }}>모델 목록 새로고침</Button>
    <Text fontSize="sm">선택된 모델 · {label(status.selected)}</Text>
    <Text fontSize="sm">Ollama 실행 중 · {status.runningError ? '확인 불가' :
      status.runningModels.map(model => `${label(model.id)}${model.contextLength ? ` (${model.contextLength})` : ''}`).join(', ') ||
      '없음'}</Text>
    {selected && <Text fontSize="sm">
      Thinking {({ disabled: '꺼짐', default: '모델 기본값', unsupported: '미지원' })[selected.thinking]}
      {' · '}도구 {selected.tools ? '지원' : '미지원'}
      {' · '}이미지 {selected.vision ? '지원' : '미지원'}
      {' · '}컨텍스트 {selected.configuredContextLength ?? 'Ollama 기본값'}
    </Text>}
    <Text role="status" fontSize="sm">{requestError || message}</Text>
    {(status.catalogError || refreshError) && <Text fontSize="sm" role="alert">{refreshError || status.catalogError}</Text>}
    {!loading && !status.ready && !status.catalogError && !refreshError && selected?.available && (
      <button type="button" onClick={() => void select([status.selected])}>현재 모델 다시 로드</button>
    )}
  </>;
}
