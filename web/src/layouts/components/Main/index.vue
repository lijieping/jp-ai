<!-- Main -->
<script setup lang="ts">
import { useDesignStore } from '@/stores';
import { useKeepAliveStore } from '@/stores/modules/keepAlive';

const designStore = useDesignStore();
const keepAliveStore = useKeepAliveStore();

const transitionName = computed(() => designStore.pageAnimateType);

// 刷新当前路由页面缓存方法
const isRouterShow = ref(true);
const refreshMainPage = (val: boolean) => (isRouterShow.value = val);
provide('refresh', refreshMainPage);
</script>

<template>
  <el-main class="layout-main">
    <router-view v-slot="{ Component, route }">
      <transition :name="transitionName" mode="out-in" appear>
        <keep-alive :max="10" :include="keepAliveStore.keepAliveName">
          <component :is="Component" v-if="isRouterShow" :key="route.path" />
        </keep-alive>
      </transition>
    </router-view>
  </el-main>
</template>

<style scoped lang="scss">
.layout-main {
  overflow: hidden;
  height: 100%;
}

/* 带id聊天页面：中间缩放动画 */
// .zoom-fade-enter-from {
//   transform: scale(0.9); /* 进入前：缩小隐藏 */
//   opacity: 0;
// }
// .zoom-fade-enter-active,
// .zoom-fade-leave-active {
//   transition: all 0.3s; /* 缓入动画 */
// }
// .zoom-fade-enter-to {
//   transform: scale(1); /* 进入后：正常大小 */
//   opacity: 1;
// }
// .zoom-fade-leave-from {
//   transform: scale(1); /* 离开前：正常大小 */
//   opacity: 1;
// }
// .zoom-fade-leave-to {
//   transform: scale(0.9); /* 离开后：缩小隐藏 */
//   opacity: 0;
// }
</style>
