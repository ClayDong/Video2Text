# Bili-fei 进度持久化模块

"""
进度持久化模块
- 跟踪批处理进度
- 断点续传支持
- 完成状态记录
"""

import os
import json
import time
import threading
from pathlib import Path
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field, asdict
from datetime import datetime


@dataclass
class TaskProgress:
    """任务进度记录"""
    task_id: str
    url: str
    status: str  # pending, processing, completed, failed, skipped
    progress: float = 0.0  # 0-100
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    failed_reason: Optional[str] = None
    retry_count: int = 0
    output_files: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ProgressTracker:
    """进度跟踪器 - 支持持久化和恢复"""

    def __init__(self, progress_file: Optional[Path] = None):
        self.progress_file = progress_file or Path(".progress.json")
        self._lock = threading.RLock()
        self._tasks: Dict[str, TaskProgress] = {}
        self._load_progress()

    def _load_progress(self) -> None:
        """从文件加载进度"""
        if not self.progress_file.exists():
            self._tasks = {}
            return

        try:
            with open(self.progress_file, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # 转换为 TaskProgress 对象
            for task_id, task_data in data.get('tasks', {}).items():
                self._tasks[task_id] = TaskProgress(**task_data)

            self._last_update = data.get('last_update', 0)
            self._completed_count = data.get('completed_count', 0)
            self._failed_count = data.get('failed_count', 0)
            self._retry_counts = data.get('retry_counts', {})

        except (json.JSONDecodeError, KeyError, TypeError) as e:
            # 文件损坏或格式错误，重置进度
            self._tasks = {}
            self._last_update = 0
            self._completed_count = 0
            self._failed_count = 0
            self._retry_counts = {}
            print(f"警告: 进度文件加载失败，重置进度: {e}")

    def _save_progress(self) -> None:
        """保存进度到文件"""
        try:
            data = {
                'tasks': {tid: task.to_dict() for tid, task in self._tasks.items()},
                'last_update': time.time(),
                'completed_count': self._completed_count,
                'failed_count': self._failed_count,
                'retry_counts': self._retry_counts
            }

            # 写入临时文件，成功后重命名（避免写入中断）
            temp_file = self.progress_file.with_suffix('.tmp')
            with open(temp_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())

            temp_file.rename(self.progress_file)

        except Exception as e:
            print(f"错误: 保存进度失败: {e}")

    def _cleanup_old_progress(self, max_age_days: int = 7) -> None:
        """清理过期的进度记录"""
        cutoff_time = time.time() - (max_age_days * 86400)  # 7 天

        expired_tasks = [
            task_id for task_id, task in self._tasks.items()
            if task.completed_at and task.status in ('completed', 'failed')
            and (self._tasks[task_id].completed_at is None or
                 time.mktime(datetime.strptime(task.completed_at, "%Y-%m-%d %H:%M:%S").timetuple()) < cutoff_time)
        ]

        for task_id in expired_tasks:
            del self._tasks[task_id]

        if expired_tasks:
            self._save_progress()

    def record_task(
        self,
        task_id: str,
        url: str,
        status: str = "pending",
        progress: float = 0.0,
        failed_reason: Optional[str] = None,
        output_files: Optional[Dict[str, str]] = None
    ) -> TaskProgress:
        """
        记录任务进度

        Args:
            task_id: 任务唯一标识
            url: 原始 URL
            status: 任务状态
            progress: 进度百分比 (0-100)
            failed_reason: 失败原因（可选）
            output_files: 输出文件列表 {type: path}

        Returns:
            任务进度对象
        """
        with self._lock:
            current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            if task_id not in self._tasks:
                self._tasks[task_id] = TaskProgress(
                    task_id=task_id,
                    url=url,
                    status=status,
                    progress=progress
                )

            task = self._tasks[task_id]

            # 更新状态
            if status == "processing" and task.status == "pending":
                task.started_at = current_time

            if status == "completed":
                task.completed_at = current_time
                self._completed_count += 1
            elif status == "failed":
                task.failed_reason = failed_reason
                self._failed_count += 1

            # 更新进度
            task.status = status
            task.progress = progress
            task.retry_count = self._retry_counts.get(task_id, 0)

            if output_files:
                task.output_files.update(output_files)

            # 更新最后时间戳
            self._last_update = time.time()

            # 保存进度
            self._save_progress()

            return task

    def get_task(self, task_id: str) -> Optional[TaskProgress]:
        """获取任务进度"""
        return self._tasks.get(task_id)

    def get_all_tasks(self) -> List[TaskProgress]:
        """获取所有任务进度"""
        return list(self._tasks.values())

    def get_pending_tasks(self) -> List[TaskProgress]:
        """获取待处理任务"""
        return [t for t in self._tasks.values() if t.status == "pending"]

    def get_processing_tasks(self) -> List[TaskProgress]:
        """获取进行中的任务"""
        return [t for t in self._tasks.values() if t.status == "processing"]

    def get_completed_tasks(self) -> List[TaskProgress]:
        """获取已完成任务"""
        return [t for t in self._tasks.values() if t.status == "completed"]

    def get_failed_tasks(self) -> List[TaskProgress]:
        """获取失败任务"""
        return [t for t in self._tasks.values() if t.status == "failed"]

    def get_summary(self) -> Dict[str, Any]:
        """获取进度摘要"""
        return {
            'total_tasks': len(self._tasks),
            'pending': len(self.get_pending_tasks()),
            'processing': len(self.get_processing_tasks()),
            'completed': len(self.get_completed_tasks()),
            'failed': len(self.get_failed_tasks()),
            'completed_count': self._completed_count,
            'failed_count': self._failed_count,
            'last_update': datetime.fromtimestamp(
                self._last_update
            ).strftime("%Y-%m-%d %H:%M:%S") if self._last_update else None,
            'retry_counts': self._retry_counts
        }

    def increment_retry(self, task_id: str) -> int:
        """增加重试次数"""
        with self._lock:
            if task_id not in self._retry_counts:
                self._retry_counts[task_id] = 0
            self._retry_counts[task_id] += 1
            self._save_progress()
            return self._retry_counts[task_id]

    def get_retry_count(self, task_id: str) -> int:
        """获取重试次数"""
        return self._retry_counts.get(task_id, 0)

    def clear(self) -> None:
        """清空所有进度"""
        with self._lock:
            self._tasks = {}
            self._completed_count = 0
            self._failed_count = 0
            self._retry_counts = {}
            self._last_update = time.time()
            self._save_progress()

    def remove_task(self, task_id: str) -> bool:
        """移除任务记录"""
        with self._lock:
            if task_id in self._tasks:
                del self._tasks[task_id]
                if task_id in self._retry_counts:
                    del self._retry_counts[task_id]
                self._save_progress()
                return True
            return False

    def save_for_resumption(
        self,
        task_id: str,
        current_step: str,
        progress_data: Dict[str, Any]
    ) -> None:
        """
        为断点续传保存中间状态

        Args:
            task_id: 任务 ID
            current_step: 当前步骤
            progress_data: 进度数据（音频路径、已转写部分等）
        """
        with self._lock:
            if task_id not in self._tasks:
                return

            task = self._tasks[task_id]
            task.output_files['_resume_data'] = json.dumps({
                'current_step': current_step,
                'progress_data': progress_data,
                'timestamp': datetime.now().isoformat()
            })

            self._save_progress()


# 全局进度跟踪器实例
_global_tracker: Optional[ProgressTracker] = None


def get_progress_tracker(progress_file: Optional[Path] = None) -> ProgressTracker:
    """获取全局进度跟踪器实例"""
    global _global_tracker
    if _global_tracker is None:
        _global_tracker = ProgressTracker(progress_file)
    return _global_tracker


def reset_progress_tracker() -> None:
    """重置全局进度跟踪器"""
    global _global_tracker
    _global_tracker = None
