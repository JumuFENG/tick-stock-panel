import { lazy } from 'react'
import { TrendingUp } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const WideBase = lazy(() => import('./Page').then(m => ({ default: m.WideBase })))

const extension: FrontendExtension = {
  id: 'official.wide-base-flow',
  apiVersion: 1,
  routes: [
    { id: 'wide-base', path: '/wide-base', component: WideBase },
  ],
  navigation: [
    { id: 'wide-base', routeId: 'wide-base', label: '宽基动向', icon: TrendingUp },
  ],
}

export default extension
