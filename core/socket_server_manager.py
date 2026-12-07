"""
Socket Server 管理器
管理每個房間的 Node.js TCP/IP Socket Server
"""
import subprocess
import signal
import json
import os
from pathlib import Path
from typing import Dict, Optional, Tuple
from utils.logger import get_logger

logger = get_logger(__name__)


class SocketServerManager:
    """Socket Server 管理器"""
    
    def __init__(self):
        """初始化 Socket Server 管理器"""
        self.servers: Dict[str, subprocess.Popen] = {}  # room_id -> process
        self.server_info: Dict[str, dict] = {}  # room_id -> {ip, port, name}
        
        # 獲取 Node.js 腳本路徑
        current_file = Path(__file__).resolve()
        project_root = current_file.parent.parent
        self.server_script = project_root / "servers" / "room_socket_server.js"
        
        # 檢查 Node.js 是否可用
        self._check_node_available()
        
        logger.info("Socket Server 管理器已初始化")
    
    def _check_node_available(self) -> bool:
        """檢查 Node.js 是否可用"""
        try:
            result = subprocess.run(
                ['node', '--version'],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                logger.info(f"Node.js 可用: {result.stdout.strip()}")
                return True
        except (subprocess.TimeoutExpired, FileNotFoundError) as e:
            logger.warning(f"Node.js 不可用: {e}")
            logger.warning("Socket Server 功能將無法使用，請安裝 Node.js")
            return False
        return False
    
    def _script_for_room(self, room_id: str) -> Path:
        """展覽房間使用專屬的 server，其他房間維持原本的 room_socket_server.js。"""
        from core.exhibition import is_exhibition_room
        from core.room_registry import RoomRegistry
        registry = RoomRegistry()
        try:
            room = registry.get_room(room_id)
        finally:
            registry.close()
        if room and is_exhibition_room(room):
            return self.server_script.with_name("exhibition_socket_server.js")
        return self.server_script

    def start_server(
        self,
        room_id: str,
        room_name: str,
        socket_ip: str,
        socket_port: int,
        saved_user_position_z=None
    ) -> Tuple[bool, str]:
        """
        啟動房間的 Socket Server
        
        Args:
            room_id: 房間 ID
            room_name: 房間名稱
            socket_ip: Socket Server IP 地址
            socket_port: Socket Server 端口
        
        Returns:
            (成功, 訊息)
        """
        try:
            # 檢查是否已經在運行
            if room_id in self.servers:
                process = self.servers[room_id]
                if process.poll() is None:  # 進程仍在運行
                    logger.warning(f"房間 {room_name} 的 Socket Server 已在運行")
                    return False, "Socket Server 已在運行"
                else:
                    # 進程已結束，清理
                    del self.servers[room_id]
                    if room_id in self.server_info:
                        del self.server_info[room_id]
            
            # 檢查腳本是否存在
            server_script = self._script_for_room(room_id)
            if not server_script.exists():
                error_msg = f"Socket Server 腳本不存在: {server_script}"
                logger.error(error_msg)
                return False, error_msg
            
            # 準備日誌文件
            log_dir = self.server_script.parent.parent / "logs" / "socket_servers"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file_path = log_dir / f"room_{room_id}_{socket_port}.log"
            
            # 啟動 Node.js 進程
            cmd = [
                'node',
                str(server_script),
                room_id,
                room_name,
                socket_ip,
                str(socket_port)
            ]

            env = os.environ.copy()
            # 使用者位置記憶：可傳 Room.user_position_targets()（x/y/z + 個別設備），
            # 也相容舊寫法只傳一個 z 數值
            targets = saved_user_position_z
            if not isinstance(targets, dict):
                targets = {"z": targets}
            for axis in ("x", "y", "z"):
                env_key = f'QQQUEST_USER_POSITION_{axis.upper()}'
                if targets.get(axis) is not None:
                    env[env_key] = str(float(targets[axis]))
                else:
                    env.pop(env_key, None)
            if targets.get("devices"):
                env['QQQUEST_USER_POSITION_DEVICES'] = json.dumps(targets["devices"])
            else:
                env.pop('QQQUEST_USER_POSITION_DEVICES', None)
            
            logger.info(f"正在啟動 Socket Server: {room_name} ({socket_ip}:{socket_port})")
            logger.debug(f"執行命令: {' '.join(cmd)}")
            logger.debug(f"日誌文件: {log_file_path}")
            
            # 打開日誌文件用於寫入
            # 注意：這裡我們不使用 with 語句，因為進程需要一直持有文件句柄
            # 文件句柄會在進程結束時由操作系統關閉，或者我們可以在 stop_server 中處理
            # 用 "w"（每次啟動就清空重來）而非 "a"（一直累加）——避免 Node log 無限長把磁碟撐爆。
            # 心跳已在 Node 端過濾，單次連線期間 log 成長很慢；要保留歷史就手動備份此檔。
            log_file = open(log_file_path, "w", encoding="utf-8")
            
            # 啟動進程（不等待完成），重定向輸出到日誌文件
            process = subprocess.Popen(
                cmd,
                stdout=log_file,
                stderr=subprocess.STDOUT, # stderr 也重定向到 stdout (即日誌文件)
                text=True,
                cwd=self.server_script.parent.parent,
                env=env
            )
            
            # 等待一下，檢查是否成功啟動
            import time
            time.sleep(1.0) # 稍微增加等待時間確保啟動
            
            if process.poll() is not None:
                # 進程已結束（可能啟動失敗）
                # 由於輸出重定向到了文件，我們需要讀取文件來獲取錯誤信息
                log_file.close() # 關閉文件句柄以便讀取
                
                error_content = ""
                if log_file_path.exists():
                    try:
                        with open(log_file_path, "r", encoding="utf-8") as f:
                            lines = f.readlines()
                            error_content = "".join(lines[-10:]) # 取最後 10 行
                    except Exception:
                        error_content = "無法讀取日誌文件"
                
                error_msg = f"Socket Server 啟動失敗: {error_content}"
                logger.error(error_msg)
                return False, error_msg
            
            # 保存進程和資訊
            # 注意：我們保存 log_file 對象引用，以便在停止時關閉它（雖然 Popen 默認會處理，但顯式關閉更好）
            # 不過 subprocess 文檔說：If you wish to capture stdin, stdout, or stderr... you need to pass PIPE...
            # If you pass a file object... Popen will handle closing it? 
            # 實際上，Popen 不會自動關閉傳入的文件對象，我們應該在父進程中關閉它，但在 Popen 啟動後關閉它可能會導致子進程寫入失敗？
            # 不，對於文件對象，一旦傳遞給 Popen，子進程繼承了文件描述符。父進程可以（也應該）關閉它，除非父進程也要寫入。
            # 讓我們保持簡單，不保存 log_file 對象，讓 GC 處理或依賴操作系統。
            # 更安全的做法是：在父進程中，只要 process 啟動了，我們就可以關閉我們端的 file handle，因為子進程已經有了自己的 handle。
            # 但是為了安全起見（有些平台差異），我們暫時保持打開，或者存入 server_info 以便後續清理。
            
            # 決定：讓它保持打開，反正 Python GC 會在引用計數為 0 時關閉它。
            # 由於我們沒有將 log_file 存入 self，它在這個 scope 結束時應該會被釋放。
            # 但等等，如果我們關閉了它，子進程還能寫嗎？
            # 在 POSIX 上，子進程繼承了 FD，父進程關閉 python file object 應該沒問題。
            # 在 Windows 上可能不同。
            # 一般最佳實踐：
            # log_fp = open(...)
            # Popen(..., stdout=log_fp, ...)
            # log_fp.close() # 在父進程中關閉
            
            # 我們嘗試在成功啟動後關閉它
            # log_file.close() 
            
            self.servers[room_id] = process
            self.server_info[room_id] = {
                'ip': socket_ip,
                'port': socket_port,
                'name': room_name
            }
            
            logger.info(f"✅ Socket Server 已啟動: {room_name} ({socket_ip}:{socket_port})")
            return True, f"Socket Server 已啟動: {socket_ip}:{socket_port}"
        
        except Exception as e:
            error_msg = f"啟動 Socket Server 失敗: {str(e)}"
            logger.error(error_msg)
            return False, error_msg
    
    def stop_server(self, room_id: str) -> Tuple[bool, str]:
        """
        停止房間的 Socket Server
        
        Args:
            room_id: 房間 ID
        
        Returns:
            (成功, 訊息)
        """
        try:
            if room_id not in self.servers:
                return False, "Socket Server 未運行"
            
            process = self.servers[room_id]
            
            # 檢查進程是否仍在運行
            if process.poll() is not None:
                # 進程已結束
                del self.servers[room_id]
                if room_id in self.server_info:
                    del self.server_info[room_id]
                return False, "Socket Server 未運行"
            
            # 發送 SIGTERM 信號
            process.terminate()
            
            # 等待進程結束（最多 5 秒）
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # 強制終止
                logger.warning(f"Socket Server 未響應 SIGTERM，強制終止: {room_id}")
                process.kill()
                process.wait()
            
            # 清理
            del self.servers[room_id]
            if room_id in self.server_info:
                server_info = self.server_info[room_id]
                del self.server_info[room_id]
                logger.info(f"✅ Socket Server 已停止: {server_info['name']}")
                return True, f"Socket Server 已停止"
            else:
                logger.info(f"✅ Socket Server 已停止: {room_id}")
                return True, "Socket Server 已停止"
        
        except Exception as e:
            error_msg = f"停止 Socket Server 失敗: {str(e)}"
            logger.error(error_msg)
            return False, error_msg
    
    def restart_server(
        self,
        room_id: str,
        room_name: str,
        socket_ip: str,
        socket_port: int,
        saved_user_position_z=None
    ) -> Tuple[bool, str]:
        """
        重啟房間的 Socket Server
        
        Args:
            room_id: 房間 ID
            room_name: 房間名稱
            socket_ip: Socket Server IP 地址
            socket_port: Socket Server 端口
        
        Returns:
            (成功, 訊息)
        """
        # 先停止
        self.stop_server(room_id)
        
        # 再啟動
        return self.start_server(room_id, room_name, socket_ip, socket_port, saved_user_position_z)
    
    def is_server_running(self, room_id: str) -> bool:
        """
        檢查房間的 Socket Server 是否在運行
        
        Args:
            room_id: 房間 ID
        
        Returns:
            是否在運行
        """
        if room_id not in self.servers:
            return False
        
        process = self.servers[room_id]
        return process.poll() is None
    
    def get_server_info(self, room_id: str) -> Optional[dict]:
        """
        獲取 Socket Server 資訊
        
        Args:
            room_id: 房間 ID
        
        Returns:
            Socket Server 資訊字典，不存在返回 None
        """
        return self.server_info.get(room_id)
    
    def stop_all_servers(self):
        """停止所有 Socket Server"""
        room_ids = list(self.servers.keys())
        for room_id in room_ids:
            self.stop_server(room_id)
        logger.info("所有 Socket Server 已停止")
    
    def cleanup(self):
        """清理資源（停止所有服務器）"""
        self.stop_all_servers()


# 全局實例
_socket_server_manager: Optional[SocketServerManager] = None


def get_socket_server_manager() -> SocketServerManager:
    """獲取 Socket Server 管理器實例（單例模式）"""
    global _socket_server_manager
    if _socket_server_manager is None:
        _socket_server_manager = SocketServerManager()
    return _socket_server_manager

