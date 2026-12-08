import type { ChatMessageVo, GetChatListParams, TaskCreateDTO } from './types';
import { get, post } from '@/utils/request';

// 提交执行任务
export const create_task = (data: TaskCreateDTO) => post('/task', data).json();

// 生成会话标题（非流式，等结果）
export const generate_task_title = (taskId: string) => post<string>(`/task/${taskId}/title`).json();

// 获取当前会话的聊天记录
export function getChatList(params: GetChatListParams) {
  return get<ChatMessageVo[]>('/conversation/' + params.sessionId + '/message/list', params).json();
}

export function getModelList() {
  return get<string[]>('/metadata/model-types').json();
}

