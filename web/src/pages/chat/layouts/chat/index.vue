<!-- 每个回话对应的聊天内容 -->
<script setup lang="ts">
import type { BubbleProps } from 'vue-element-plus-x/types/Bubble';
import type { BubbleListInstance } from 'vue-element-plus-x/types/BubbleList';
import type { FilesCardProps } from 'vue-element-plus-x/types/FilesCard';
import { Sender } from 'vue-element-plus-x';
import { useRoute } from 'vue-router';
import { create_task, generate_task_title, getModelList } from '@/api';
import type { ChatMessageVo } from '@/api/chat/types';

import { useChatStore } from '@/stores/modules/chat';
import { useFilesStore } from '@/stores/modules/files';
import { useSessionStore } from '@/stores/modules/session';
import defaultAvatar from '@/assets/images/default-avatar.png'
import agentAvatar from '@/assets/images/agent-avatar.png'

type MessageItem = BubbleProps & {
  key: number;
  role: 'user' | 'assistant';
  avatar: string;
  content: string;
  thumbUp:boolean;
  thumbDown:boolean;
};

const route = useRoute();
const chatStore = useChatStore();
const filesStore = useFilesStore();
const sessionStore = useSessionStore();

// 会话 id 走 query 参数，无 id 表示新建会话
const sessionId = computed(() => {
  const id = route.query.sessionId;
  return Array.isArray(id) ? id[0] : id;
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

onMounted(async () => {
  // header 默认关闭，主动打开让模型选择器常显
  senderRef.value?.openHeader();
  try {
    const models = await getModelList();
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

    // 判断的当前会话id是否有聊天记录，有缓存则直接赋值展示
    if (chatStore.chatMap[`${id}`] && chatStore.chatMap[`${id}`].length) {
      const vo = chatStore.chatMap[`${id}`] as MessageItem[];
      bubbleItems.value = vo
      // 滚动到底部
      setTimeout(() => {
        bubbleListRef.value?.scrollToBottom();
      }, 350);
      return;
    }

    // 无缓存则请求聊天记录
    await chatStore.requestChatList(`${id}`);
    // 请求聊天记录后，赋值回显，并滚动到底部
    bubbleItems.value = chatStore.chatMap[`${id}`] as MessageItem[];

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
    if (isFirst) {
      const title = await generate_task_title(taskId);
      sessionStore.updateConvTitle(threadId, title);
    }
  }
  catch (err) {
    handleError(err);
  }
  finally {
    isLoading.value = false;
  }
}

// 添加消息 - 维护聊天记录
function addMessage(message: string, isUser: boolean) {
  const i = bubbleItems.value.length;
  const obj: MessageItem = {
    key: i,
    avatar: isUser ? avatar.value : aiAvatar.value,
    avatarSize: '32px',
    role: isUser ? 'user' : 'assistant',
    placement: isUser ? 'end' : 'start',
    isMarkdown: !isUser,
    loading: !isUser,
    typing: !isUser,
    noStyle: !isUser,
    content: message || '',
    thumbUp:false,
    thumbDown:false,
  };
  bubbleItems.value.push(obj);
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
          <!-- chat 内容走 markdown -->
          <XMarkdown v-if="item.content && item.role === 'assistant'" :markdown="item.content" class="markdown-body" :themes="{ light: 'github-light', dark: 'github-dark' }" default-theme-mode="dark" />
          <!-- user 内容 纯文本 -->
          <div v-if="item.content && item.role === 'user'" class="user-content">
            {{ item.content }}
          </div>
          <!-- 空内容占位符，防止ElOnlyChild错误 -->
          <div v-else class="empty-content"></div>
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
