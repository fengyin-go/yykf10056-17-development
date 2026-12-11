import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import SoilTubeView from '@/views/SoilTubeView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    // 测土样管批量交割是带并发回执/幂等语义的专用工作台，优先于通用模块动态路由。
    { path: '/soiltube', name: 'soil-tube', component: SoilTubeView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
