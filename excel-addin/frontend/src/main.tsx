import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { GlobalTooltip } from './components/GlobalTooltip'
import { installDownloadInterceptor } from './services/download'
import './styles.css'

// 后端产物链接是跨源的，<a download> 会退化成整页导航（json/图片会把面板顶掉），统一改走 blob 下载
installDownloadInterceptor()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
    {/* 接管所有 title：系统提示是黑底，统一换成灰底浮层 */}
    <GlobalTooltip />
  </React.StrictMode>,
)
