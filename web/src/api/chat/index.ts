import type { ChatMessageVo, GetChatListParams, PageVo, TaskCreateDTO, TaskStepVo, TaskVo } from './types';
import { get, post } from '@/utils/request';

// 提交执行任务
export const create_task = (data: TaskCreateDTO) => post('/task', data).json();

// 生成会话标题（非流式，等结果）
export const generate_task_title = (taskId: string) => post<string>(`/task/${taskId}/title`).json();

// 获取当前会话的聊天记录（旧接口，保留兼容）
export function getChatList(params: GetChatListParams) {
  return get<ChatMessageVo[]>('/conversation/' + params.sessionId + '/message/list', params).json();
}

// 获取会话的历史步骤（含 user step 与 assistant/tool step）
export function getTaskSteps(threadId: string) {
  return get<TaskStepVo[]>('/task/steps', { thread_id: threadId }).json();
}

// 按会话分页查询任务（按 created_at 倒序）
export function getTaskPage(threadId: string, curPage = 1, pageSize = 10) {
  return get<PageVo<TaskVo>>('/task/page', {
    thread_id: threadId,
    cur_page: curPage,
    page_size: pageSize,
  }).json();
}

export function getModelList() {
  return get<string[]>('/metadata/model-types').json();
}

