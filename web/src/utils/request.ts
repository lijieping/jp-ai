import hookFetch from 'hook-fetch';
import { sseTextDecoderPlugin } from 'hook-fetch/plugins';

interface BaseResponse {
  code: number;
  data: never;
  msg: string;
  rows: never;
}

export const request = hookFetch.create<BaseResponse, 'data' | 'rows'>({
  baseURL: import.meta.env.VITE_API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
  // 后端uvicron，分隔符为\r\n
  plugins: [sseTextDecoderPlugin({ splitSeparator:'\r\n', json: true, prefix: 'data:', doneSymbol: '[DONE]' })], 
});

export const request4File = hookFetch.create<BaseResponse, 'data' | 'rows'>({
  baseURL: import.meta.env.VITE_API_URL,
  plugins: [sseTextDecoderPlugin({ json: true, prefix: 'data:' })],
});

export const post = request.post;

export const get = request.get;

export const put = request.put;

export const del = request.delete;

export const postFile = request4File.post;

export default request;
