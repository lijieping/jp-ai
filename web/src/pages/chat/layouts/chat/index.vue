<!-- 每个回话对应的聊天内容 -->
<script setup lang="ts">
import type { BubbleProps } from 'vue-element-plus-x/types/Bubble';
import type { BubbleListInstance } from 'vue-element-plus-x/types/BubbleList';
import type { FilesCardProps } from 'vue-element-plus-x/types/FilesCard';
import { Sender } from 'vue-element-plus-x';
import { useRoute } from 'vue-router';
import { create_task, generate_task_title, getModelList, getTaskPage, getTaskSteps } from '@/api';
import type { ChatMessageVo, TaskStepVo, TaskVo } from '@/api/chat/types';

import { useFilesStore } from '@/stores/modules/files';
import { useSessionStore } from '@/stores/modules/session';
import defaultAvatar from '@/assets/images/default-avatar.png'
import agentAvatar from '@/assets/images/agent-avatar.png'

type MessageItem = BubbleProps & {
  key: number;
  role: 'user' | 'assistant';
  avatar: string;
  content: string;
  reasoningSteps: { node: string; content: string }[];
  openReasoning: string[];
  thumbUp:boolean;
  thumbDown:boolean;
};

const route = useRoute();
const filesStore = useFilesStore();
const sessionStore = useSessionStore();

// 会话 id 走 query 参数，无 id 表示新建会话
const sessionId = computed(() => {
  const id = Array.isArray(route.query.sessionId) ? route.query.sessionId[0] : route.query.sessionId;
  return id && id !== 'undefined' && id !== 'null' ? id : undefined;
});
// 无 id 时暂存首条消息，会话创建后由 watch 发送
const pendingFirstMessage = ref<string | null>(null);

// 用户头像
const avatar = computed(() => defaultAvatar);
// ai助手头像
const aiAvatar = computed(() =>  agentAvatar);
const inputValue = ref('');
const modelOptions = ref<string[]>(['qwen-max']);
const selectedModel = ref('qwen-max');
const senderRef = ref<InstanceType<typeof Sender> | null>(null);
const bubbleItems = ref<MessageItem[]>([]);
const bubbleListRef = ref<BubbleListInstance | null>(null);

const isLoading = ref(false);

let activeStream: EventSource | null = null;
const streamSeen = new Set<number>();

function closeTaskStream() {
  if (activeStream) {
    activeStream.close();
    activeStream = null;
  }
}

// 订阅任务流：后端 SSE 为 event: chunk（data=JSON{id,seq,kind,payload}）与 event: done
function openTaskStream(taskId: string, answer: MessageItem) {
  closeTaskStream();
  streamSeen.clear();
  const base = import.meta.env.VITE_API_URL ?? '';
  const es = new EventSource(`${base}/task/${taskId}/stream?last_id=0-0`);
  activeStream = es;

  es.addEventListener('chunk', (event) => {
    const chunk = JSON.parse((event as MessageEvent).data) as {
      seq: number;
      kind: string;
      payload: { type?: string; node?: string; content?: string };
    };
    if (streamSeen.has(chunk.seq))
      return;
    streamSeen.add(chunk.seq);
    const payload = chunk.payload ?? {};
    if (payload.type === 'node_update') {
      answer.reasoningSteps.push({
        node: String(payload.node ?? ''),
        content: String(payload.content ?? ''),
      });
    }
    else {
      answer.content += String(payload.content ?? '');
    }
    bubbleListRef.value?.scrollToBottom();
  });

  es.addEventListener('done', () => {
    closeTaskStream();
    const id = sessionId.value;
    // 结束后用 DB 历史对账，拿到权威正文（流里是逐字 token）
    if (id)
      loadHistory(id);
  });

  es.onerror = () => {
    // 连接中断即关闭，已渲染内容保留；重连可从 last_id 续，暂不做
    closeTaskStream();
  };
}

onBeforeUnmount(closeTaskStream);

onMounted(async () => {
  // header 默认关闭，主动打开让模型选择器常显
  senderRef.value?.openHeader();
  try {
    const res = await getModelList();
    const models = res.data ?? [];
    modelOptions.value = models;
    if (models.length) selectedModel.value = models[0];
  }
  catch (err) {
    handleError(err);
  }
});

watch(
  sessionId,
  async (id) => {
    // 切换会话时先断开上一条流
    closeTaskStream();
    if (!id) {
      // 新建会话：清空上一会话的消息和输入
      bubbleItems.value = [];
      inputValue.value = '';
      return;
    }

    // 首条消息：会话刚创建完成，直接发送，不走历史回显
    if (pendingFirstMessage.value) {
      const firstMessage = pendingFirstMessage.value;
      pendingFirstMessage.value = null;
      await submitTask(firstMessage, id, true);
      return;
    }

    // 切换会话时清空输入框，避免误发到新会话
    inputValue.value = '';

    // 先查是否有执行中的 task；有则历史里该 task 的 assistant 部分交给流渲染，避免重复
    const active = await findActiveTask(id);
    await loadHistory(id, active?.task_id);
    if (active)
      startActiveStream(active);

    // 滚动到底部
    setTimeout(() => {
      bubbleListRef.value?.scrollToBottom();
    }, 350);
  },
  { immediate: true, deep: true },
);

// 封装错误处理逻辑
async function handleError(err: any) {
  const detail = await err.response?.json()
  .then((rspJson:any) => (typeof rspJson?.detail === 'string' && rspJson.detail.trim() ? rspJson.detail : '系统错误'))
  .catch(() => '系统错误');
  ElMessage.error(detail);
}

// 提交消息：无 id 时先创建会话，创建完成后由 watch 提交首条任务
function handleSubmit(text: string) {
  if (pendingFirstMessage.value)
    return;
  const id = sessionId.value;
  if (id) {
    submitTask(text, id, false);
    return;
  }
  pendingFirstMessage.value = text;
  sessionStore.createSessionList({
    sessionContent: text,
    sessionTitle: text.slice(0, 10),
    remark: text.slice(0, 10),
  }).catch(() => {
    pendingFirstMessage.value = null;
  });
}

async function submitTask(content: string, threadId: string, isFirst: boolean) {
  isLoading.value = true;
  inputValue.value = '';
  addMessage(content, true);
  bubbleListRef.value?.scrollToBottom();
  try {
    const taskId = crypto.randomUUID();
    await create_task({ task_id: taskId, thread_id: threadId, content, model: selectedModel.value });
    // 先挂上 assistant 占位气泡并开始订阅，再生成标题，避免标题阻塞首字
    // 必须持有响应式代理，否则后续改 content 不会触发视图更新
    const answer = reactive(makeBubble('', false));
    bubbleItems.value.push(answer);
    bubbleListRef.value?.scrollToBottom();
    openTaskStream(taskId, answer);
    if (isFirst) {
      const res = await generate_task_title(taskId);
      sessionStore.updateConvTitle(threadId, res.data);
    }
  }
  catch (err) {
    handleError(err);
  }
  finally {
    isLoading.value = false;
  }
}

let bubbleKey = 0;

function makeBubble(message: string, isUser: boolean): MessageItem {
  return {
    key: bubbleKey++,
    avatar: isUser ? avatar.value : aiAvatar.value,
    avatarSize: '32px',
    role: isUser ? 'user' : 'assistant',
    placement: isUser ? 'end' : 'start',
    isMarkdown: !isUser,
    // Bubble 组件在 loading=true 时只渲染 loading 动画、不渲染 content，故必须为 false
    loading: false,
    typing: false,
    noStyle: !isUser,
    content: message || '',
    reasoningSteps: [],
    openReasoning: [],
    thumbUp: false,
    thumbDown: false,
  };
}

// 添加消息 - 维护聊天记录
function addMessage(message: string, isUser: boolean) {
  bubbleItems.value.push(makeBubble(message, isUser));
}

// 历史步骤 → 气泡：按 task_id 分组（一轮任务）；组内 user 起头，assistant(model) 取最后一个作正文，tool 折叠
// streamingTaskId：该任务尚未结束，assistant 部分改由流渲染，这里只保留 user step
function stepsToBubbles(steps: TaskStepVo[], streamingTaskId?: string): MessageItem[] {
  const groups = new Map<string, TaskStepVo[]>();
  for (const step of steps) {
    if (streamingTaskId && step.task_id === streamingTaskId && step.kind !== 'user')
      continue;
    const key = step.task_id ?? '';
    const list = groups.get(key) ?? [];
    list.push(step);
    groups.set(key, list);
  }

  const timeOf = (group: TaskStepVo[]) =>
    Math.min(...group.map(step => new Date(step.created_at).getTime()));

  const ordered = [...groups.values()].sort((a, b) => timeOf(a) - timeOf(b));

  const items: MessageItem[] = [];
  for (const group of ordered) {
    const sorted = [...group].sort((a, b) => {
      const byTime = new Date(a.created_at).getTime() - new Date(b.created_at).getTime();
      return byTime !== 0 ? byTime : a.seq - b.seq;
    });
    let answer: MessageItem | null = null;

    for (const step of sorted) {
      if (step.kind === 'user') {
        items.push(makeBubble(String(step.payload?.content ?? ''), true));
        answer = null;
      }
      else if (step.kind === 'assistant' && step.payload?.node === 'model') {
        if (!answer) {
          answer = makeBubble('', false);
          items.push(answer);
        }
        answer.content = String(step.payload?.content ?? '');
      }
      else if (step.kind === 'tool' || step.payload?.type === 'node_update') {
        if (!answer) {
          answer = makeBubble('', false);
          items.push(answer);
        }
        answer.reasoningSteps.push({
          node: String(step.payload?.node ?? ''),
          content: String(step.payload?.content ?? ''),
        });
      }
    }
  }
  return items;
}

async function loadHistory(threadId: string, streamingTaskId?: string) {
  try {
    const res = await getTaskSteps(threadId);
    bubbleItems.value = stepsToBubbles(res.data ?? [], streamingTaskId);
  }
  catch (err) {
    handleError(err);
  }
}

// 查询该会话最新一页里是否有 running/pending 的任务
async function findActiveTask(threadId: string): Promise<TaskVo | null> {
  try {
    const res = await getTaskPage(threadId);
    const list: TaskVo[] = res.data?.list ?? [];
    return list.find(task => task.status === 'running' || task.status === 'pending') ?? null;
  }
  catch (err) {
    handleError(err);
    return null;
  }
}

// 执行中的任务：确保 user 气泡已展示，再复用 openTaskStream 渲染后续流
function startActiveStream(task: TaskVo) {
  const hasUser = bubbleItems.value.some(item => item.role === 'user' && item.content === task.user_content);
  if (!hasUser && task.user_content)
    bubbleItems.value.push(makeBubble(task.user_content, true));
  const answer = reactive(makeBubble('', false));
  bubbleItems.value.push(answer);
  openTaskStream(task.task_id, answer);
  bubbleListRef.value?.scrollToBottom();
}

// 展开收起 事件展示（暂时注释，如需使用可取消注释）
// function handleChange(payload: { value: boolean; status: ThinkingStatus }) {
//   console.log('value', payload.value, 'status', payload.status);
// }

function handleDeleteCard(_item: FilesCardProps, index: number) {
  filesStore.deleteFileByIndex(index);
}

watch(
  () => filesStore.filesList.length,
  (val) => {
    if (val > 0) {
      nextTick(() => {
        senderRef.value?.openHeader();
      });
    }
  },
);

const copyAnswer = (item:ChatMessageVo) => {
  const clean_content = item.content.replace(/<\/?span[^>]*>/gi, '')
  navigator.clipboard.writeText(clean_content)
  ElMessage.success('复制成功')
}

const thumbUpAnswer = (item:ChatMessageVo) => {
  item.thumbUp = !item.thumbUp;
}

const thumbDownAnswer = (item:ChatMessageVo) => {
  item.thumbDown = !item.thumbDown;
}
</script>

<template>
      <div class="chat-warp">
        <BubbleList ref="bubbleListRef" :list="bubbleItems" max-height="calc(100vh - 240px)">
        <!-- <template #header="{ item }">
          <Thinking
            v-if="item.reasoning_content" v-model="item.thinlCollapse" :content="item.reasoning_content"
            :status="item.thinkingStatus" class="thinking-chain-warp" @change="handleChange"
          />
        </template> -->
        <!-- <template #header="{ item }">
          <template  v-if="item.role=='assistant'"><span>小光</span></template>
        </template> -->
        <template #content="{ item }">
          <!-- 推理节点：灰色、带 node 标题、可折叠 -->
          <el-collapse v-if="item.role === 'assistant' && item.reasoningSteps?.length" v-model="item.openReasoning" class="reasoning-collapse">
            <el-collapse-item v-for="(step, idx) in item.reasoningSteps" :key="idx" :name="String(idx)">
              <template #title>
                <span class="reasoning-title">{{ step.node }}</span>
              </template>
              <div class="thinking">{{ step.content }}</div>
            </el-collapse-item>
          </el-collapse>
          <!-- 正文走 markdown -->
          <XMarkdown v-if="item.content && item.role === 'assistant'" :markdown="item.content" class="markdown-body" :themes="{ light: 'github-light', dark: 'github-dark' }" default-theme-mode="dark" />
          <!-- user 内容 纯文本 -->
          <div v-if="item.content && item.role === 'user'" class="user-content">
            {{ item.content }}
          </div>
          <!-- 空内容占位符，防止ElOnlyChild错误 -->
          <div v-if="!item.content && !item.reasoningSteps?.length" class="empty-content"></div>
        </template>
        <template #footer="{ item }">
        <div class="footer-container">
          <el-tooltip content="点赞" placement="top">
              <el-button v-if='item.role == "assistant"' :type="item.thumbUp ? 'primary' : 'default'"  size="small" circle  @click="thumbUpAnswer(item)">
                <SvgIcon name="thumb_up" size="16" />
              </el-button>
          </el-tooltip>
          <el-tooltip content="点踩" placement="top">
            <el-button v-if='item.role == "assistant"' :type="item.thumbDown ? 'primary' : 'default'" size="small" circle  @click="thumbDownAnswer(item)">
              <SvgIcon name="thumb_down" size="16" />
            </el-button>
          </el-tooltip>
          <el-tooltip content="复制" placement="top" >
            <el-button size="small" circle @click="copyAnswer(item)" >
              <SvgIcon name="document_duplicate" size="16" />
            </el-button>
          </el-tooltip>
        </div>
    </template>
      </BubbleList>

      <Sender
        ref="senderRef" v-model="inputValue" class="chat-defaul-sender" :auto-size="{
          maxRows: 6,
          minRows: 2,
        }" variant="updown" clearable :allow-speech="false" :loading="isLoading" @submit="handleSubmit"
      >
        <template #header>
          <div class="sender-header p-12px pt-6px pb-0px">
            <div class="flex items-center gap-16px mb-8px">
              <div class="flex items-center gap-8px">
                <span class="c-[rgba(0,0,0,.6)] font-size-12px whitespace-nowrap">模型</span>
                <el-select v-model="selectedModel" size="small" style="width: 180px">
                  <el-option v-for="item in modelOptions" :key="item" :label="item" :value="item" />
                </el-select>
              </div>
            </div>
            <Attachments :items="filesStore.filesList" :hide-upload="true" @delete-card="handleDeleteCard">
              <template #prev-button="{ show, onScrollLeft }">
                <div
                  v-if="show"
                  class="prev-next-btn left-8px flex-center w-22px h-22px rounded-8px border-1px border-solid border-[rgba(0,0,0,0.08)] c-[rgba(0,0,0,.4)] hover:bg-#f3f4f6 bg-#fff font-size-10px"
                  @click="onScrollLeft"
                >
                  <el-icon>
                    <ArrowLeftBold />
                  </el-icon>
                </div>
              </template>

              <template #next-button="{ show, onScrollRight }">
                <div
                  v-if="show"
                  class="prev-next-btn right-8px flex-center w-22px h-22px rounded-8px border-1px border-solid border-[rgba(0,0,0,0.08)] c-[rgba(0,0,0,.4)] hover:bg-#f3f4f6 bg-#fff font-size-10px"
                  @click="onScrollRight"
                >
                  <el-icon>
                    <ArrowRightBold />
                  </el-icon>
                </div>
              </template>
            </Attachments>
          </div>
        </template>
      </Sender>
    </div>
</template>

<style scoped lang="scss">
.chat-warp {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  width: 100%;
  max-width: 800px;
  height: calc(100vh - 60px);
  .thinking-chain-warp {
    margin-bottom: 12px;
  }
}

:deep() {
  
/* 主回答默认大小，可按需调整 */
.answer {
  font-size: 1rem;   /* 16px 左右 */
  color: #000;
}

/* 思考区域：浅灰色 + 小一号字 */
.thinking {
  font-size: 0.875rem; /* 14px，比主回答小一点 */
  color: #9e9e9e;      /* 浅灰色 */
  padding: 6px 8px;
  border-radius: 4px;
  margin-top: 8px;
}

  .el-bubble-list {
    padding-top: 24px;
  }
  .el-bubble {
    padding: 0 12px;
    padding-bottom: 24px;
  }
  .el-typewriter {
    overflow: hidden;
    border-radius: 12px;
  }
  .reasoning-collapse {
    margin-bottom: 8px;
  }
  .reasoning-title {
    font-size: 12px;
    color: #9e9e9e;
  }
  .user-content {
    // 换行
    white-space: pre-wrap;
  }
  .markdown-body {
    background-color: transparent;
  }
  .markdown-elxLanguage-header-div {
    top: -25px !important;
  }

  // xmarkdown 样式
  .elx-xmarkdown-container {
    padding: 8px 4px;
  }
}

.chat-defaul-sender {
  width: 100%;
  margin-bottom: 22px;
}
</style>
