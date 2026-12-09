import type {
  ChatSessionVo,
  CreateSessionDTO,
  // CreateSessionVO,
  GetSessionListParams,
} from './types';
import { del, get, post, put } from '@/utils/request';

export function get_session_list(params: GetSessionListParams) {
  return get<ChatSessionVo[]>('/conv/page', params).json();
}

export function create_session(data: CreateSessionDTO) {
  return post('/conv', data).json();
}

export function update_session(data: ChatSessionVo) {
  return put('/conv/' + data.conv_id, data).json();
}

export function get_session(id: string) {
  return get<ChatSessionVo>(`/conv/${id}`).json();
}

export function delete_session(ids: string[]) {
  return del(`/conv/${ids}`).json();
}

