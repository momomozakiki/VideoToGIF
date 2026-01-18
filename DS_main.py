import sys
import os
import subprocess
import re
from pathlib import Path
from threading import Thread
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                               QHBoxLayout, QPushButton, QFileDialog, QListWidget,
                               QLabel, QProgressBar, QMessageBox, QLineEdit,
                               QGroupBox, QFormLayout, QSpinBox, QCheckBox,
                               QSplitter, QFrame)
from PySide6.QtCore import Qt, QSettings, QThread, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent


class FFmpegWorker(QThread):
    progress = Signal(int, str)  # progress percentage, current file
    finished = Signal()
    error = Signal(str)
    file_completed = Signal(str, bool)  # filename, success status

    def __init__(self, files, output_dir, fps=15, width=480, dither=False, preview_only=False, crop_settings=None):
        super().__init__()
        self.files = files
        self.output_dir = output_dir
        self.fps = fps
        self.width = width
        self.dither = dither
        self.preview_only = preview_only
        self.crop_settings = crop_settings if crop_settings else {}  # {filename: (x, y, w, h)}
        self.is_running = True

    def run(self):
        try:
            total_files = len(self.files)
            for i, file_path in enumerate(self.files):
                if not self.is_running:
                    break

                filename = Path(file_path).name
                self.progress.emit(int((i / total_files) * 100), filename)

                # Check if format is supported
                if not self.is_format_supported(file_path):
                    self.file_completed.emit(filename, False)
                    self.error.emit(f"Unsupported format: {filename}")
                    continue

                try:
                    if self.preview_only:
                        self.generate_preview(file_path)
                    else:
                        self.convert_video_to_gif(file_path)
                    self.file_completed.emit(filename, True)
                except Exception as e:
                    self.file_completed.emit(filename, False)
                    self.error.emit(f"Error converting {filename}: {str(e)}")

                # Small delay between conversions
                if i < total_files - 1:
                    self.msleep(500)  # 0.5 second delay

            self.finished.emit()
        except Exception as e:
            self.error.emit(f"Batch processing error: {str(e)}")

    def is_format_supported(self, file_path: str) -> bool:
        """Check if video format is supported using ffprobe"""
        try:
            cmd = [
                'ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=codec_name', '-of', 'default=noprint_wrappers=1:nokey=1',
                file_path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            return result.returncode == 0 and len(result.stdout.strip()) > 0
        except (subprocess.SubprocessError, FileNotFoundError):
            return False

    def get_video_dimensions(self, file_path: str):
        """Get video width and height using ffprobe"""
        try:
            cmd = [
                'ffprobe', '-v', 'error',
                '-select_streams', 'v:0',
                '-show_entries', 'stream=width,height',
                '-of', 'csv=p=0',
                file_path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                width, height = map(int, result.stdout.strip().split(','))
                return width, height
        except (subprocess.SubprocessError, FileNotFoundError, ValueError):
            pass
        return None, None

    def generate_preview(self, input_path: str):
        """Generate a 2-second preview GIF"""
        output_path = Path(self.output_dir) / f"{Path(input_path).stem}_preview.gif"
        self._run_ffmpeg_command(input_path, str(output_path), duration=2)

    def convert_video_to_gif(self, input_path: str):
        """Convert video to GIF using FFmpeg with palette optimization"""
        output_path = Path(self.output_dir) / f"{Path(input_path).stem}.gif"
        self._run_ffmpeg_command(input_path, str(output_path))

    def _run_ffmpeg_command(self, input_path: str, output_path: str, duration: int = None):
        """Shared FFmpeg command execution with error handling and progress tracking"""
        # Build filter complex string
        filter_parts = []

        # Set duration if preview
        if duration:
            filter_parts.append(f"trim=duration={duration}")

        # Apply cropping if specified for this file
        filename = Path(input_path).name
        if filename in self.crop_settings:
            x, y, w, h = self.crop_settings[filename]
            filter_parts.append(f"crop={w}:{h}:{x}:{y}")

        # Scale and fps
        filter_parts.append(f"fps={self.fps}")

        # Scale after cropping to maintain aspect ratio
        filter_parts.append(f"scale={self.width}:-1:flags=lanczos")

        # Palette generation and usage
        palette_cmd = "split[s0][s1];[s0]palettegen"
        if self.dither:
            palette_cmd += "=reserve_transparent=on:transparency_color=ffffff"
        palette_cmd += "[p];[s1][p]paletteuse"
        if self.dither:
            palette_cmd += "=dither=bayer:bayer_scale=5:diff_mode=rectangle"

        # Combine filters
        vf_filter = ",".join(filter_parts)
        vf_filter = f"{vf_filter},{palette_cmd}" if vf_filter else palette_cmd

        # Build command
        cmd = ['ffmpeg', '-y', '-i', input_path]
        if duration:
            cmd.extend(['-t', str(duration)])
        cmd.extend(['-vf', vf_filter, '-loop', '0', output_path])

        # Execute with proper cleanup and progress tracking
        process = None
        try:
            # Get video duration for progress calculation
            duration_cmd = [
                'ffprobe', '-v', 'error', '-show_entries',
                'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1',
                input_path
            ]
            duration_result = subprocess.run(duration_cmd, capture_output=True, text=True, timeout=10)
            total_duration = float(duration_result.stdout.strip()) if duration_result.returncode == 0 else 10

            # Run FFmpeg with progress capture
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                bufsize=1
            )

            # Track progress
            duration_pattern = re.compile(r"Duration: (\d{2}):(\d{2}):(\d{2})\.\d{2}")
            time_pattern = re.compile(r"time=(\d{2}):(\d{2}):(\d{2})\.\d{2}")
            start_time = 0

            for line in process.stderr:
                if not self.is_running:
                    process.terminate()
                    raise Exception("Conversion cancelled by user")

                # Parse duration from output
                if "Duration" in line:
                    match = duration_pattern.search(line)
                    if match:
                        h, m, s = map(int, match.groups())
                        total_duration = h * 3600 + m * 60 + s

                # Parse current time from output
                match = time_pattern.search(line)
                if match:
                    h, m, s = map(int, match.groups())
                    current_time = h * 3600 + m * 60 + s
                    if total_duration > 0:
                        progress = int((current_time / total_duration) * 100)
                        self.progress.emit(progress, Path(input_path).name)

            # Wait for completion with timeout (10 minutes per file)
            return_code = process.wait(timeout=600)  # 10 minutes timeout

            if return_code != 0:
                raise Exception(f"FFmpeg returned error code: {return_code}")

        except subprocess.TimeoutExpired:
            if process:
                process.kill()
            raise Exception("Conversion timed out (10 minutes)")
        except Exception as e:
            if process and process.poll() is None:
                process.terminate()
            raise e
        finally:
            if process and process.poll() is None:
                process.terminate()

    def stop(self):
        self.is_running = False


class DropListWidget(QListWidget):
    """Custom QListWidget that accepts file drops"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragDropMode(QListWidget.DragDropMode.DropOnly)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            for url in event.mimeData().urls():
                file_path = url.toLocalFile()
                if self._is_valid_video(file_path):
                    if not self._file_already_exists(file_path):
                        self.addItem(file_path)
        else:
            event.ignore()

    def _is_valid_video(self, file_path: str) -> bool:
        """Basic file extension check for video files"""
        valid_extensions = ['.mp4', '.avi', '.mov', '.mkv', '.flv', '.wmv', '.webm']
        return Path(file_path).suffix.lower() in valid_extensions

    def _file_already_exists(self, file_path: str) -> bool:
        """Check if file is already in the list"""
        for i in range(self.count()):
            if self.item(i).text() == file_path:
                return True
        return False


class VideoToGifConverter(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("High-Quality Video to GIF Converter")
        self.setMinimumSize(1000, 700)

        # Settings to remember directories and preferences
        self.settings = QSettings("FFmpegGifConverter", "App")
        self.last_input_dir = self.settings.value("last_input_dir", str(Path.home()), type=str)
        self.last_output_dir = self.settings.value("last_output_dir", str(Path.home()), type=str)

        # Video dimensions cache
        self.video_dimensions = {}  # {filename: (width, height)}
        self.crop_settings = {}  # {filename: (x, y, w, h)}

        # Initialize UI elements
        self.file_list = None
        self.add_btn = None
        self.remove_btn = None
        self.clear_btn = None
        self.preview_btn = None
        self.fps_spin = None
        self.width_spin = None
        self.dither_check = None
        self.preview_only_check = None
        self.output_dir_edit = None
        self.output_dir_btn = None
        self.progress_bar = None
        self.status_label = None
        self.convert_btn = None
        self.cancel_btn = None
        self.worker = None

        # Cropping UI elements
        self.dim_label = None
        self.crop_group = None
        self.crop_width_spin = None
        self.crop_height_spin = None
        self.crop_x_spin = None
        self.crop_y_spin = None
        self.reset_crop_btn = None
        self.crop_width_from_spin = None
        self.crop_width_to_spin = None
        self.crop_height_from_spin = None
        self.crop_height_to_spin = None

        # Setup UI
        self.setup_ui()

        # Load saved settings
        self.load_settings()

    def setup_ui(self):
        central_widget = QWidget()
        main_layout = QVBoxLayout(central_widget)

        # Create splitter for file list and preview panel
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Input Files Panel
        input_widget = QWidget()
        input_layout = QVBoxLayout(input_widget)

        input_group = QGroupBox("Input Videos (Drag & Drop Supported)")
        input_layout.addWidget(input_group)

        group_layout = QVBoxLayout(input_group)

        self.file_list = DropListWidget()
        self.file_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        group_layout.addWidget(self.file_list)

        btn_layout = QHBoxLayout()
        self.add_btn = QPushButton("Add Videos...")
        self.add_btn.clicked.connect(self.add_files)
        self.remove_btn = QPushButton("Remove Selected")
        self.remove_btn.clicked.connect(self.remove_selected)
        self.clear_btn = QPushButton("Clear All")
        self.clear_btn.clicked.connect(self.clear_all)
        self.preview_btn = QPushButton("Preview Selected")
        self.preview_btn.setEnabled(False)

        btn_layout.addWidget(self.add_btn)
        btn_layout.addWidget(self.remove_btn)
        btn_layout.addWidget(self.clear_btn)
        btn_layout.addWidget(self.preview_btn)
        btn_layout.addStretch()

        group_layout.addLayout(btn_layout)
        splitter.addWidget(input_widget)

        # Conversion Settings Panel
        settings_widget = QWidget()
        settings_layout = QVBoxLayout(settings_widget)

        # Quality Settings
        quality_group = QGroupBox("Quality Settings")
        quality_layout = QFormLayout(quality_group)

        self.fps_spin = QSpinBox()
        self.fps_spin.setRange(5, 30)
        self.fps_spin.setValue(15)
        self.fps_spin.setSuffix(" fps")

        self.width_spin = QSpinBox()
        self.width_spin.setRange(200, 1280)
        self.width_spin.setValue(480)
        self.width_spin.setSuffix(" px")
        self.width_spin.valueChanged.connect(self.update_crop_controls)

        self.dither_check = QCheckBox("Enable Dithering (better gradients, larger files)")
        self.dither_check.setChecked(False)

        quality_layout.addRow("Frame Rate:", self.fps_spin)
        quality_layout.addRow("Output Width:", self.width_spin)
        quality_layout.addRow(self.dither_check)

        # Video Dimensions Display
        dim_frame = QFrame()
        dim_frame.setFrameStyle(QFrame.Shape.StyledPanel | QFrame.Shadow.Raised)
        dim_layout = QVBoxLayout(dim_frame)

        self.dim_label = QLabel("No video selected")
        self.dim_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dim_label.setStyleSheet("font-weight: bold; color: #2196F3;")
        dim_layout.addWidget(self.dim_label)

        settings_layout.addWidget(quality_group)
        settings_layout.addWidget(dim_frame)

        # Cropping Controls
        self.crop_group = QGroupBox("Crop Settings (Single Selection Only)")
        self.crop_group.setEnabled(False)
        crop_layout = QFormLayout(self.crop_group)

        # Original dimensions (read-only)
        self.orig_width_label = QLabel("0")
        self.orig_height_label = QLabel("0")

        # Create range-based crop controls
        self.crop_width_from_spin = QSpinBox()
        self.crop_width_from_spin.setRange(0, 1920)
        self.crop_width_from_spin.setValue(0)

        self.crop_width_to_spin = QSpinBox()
        self.crop_width_to_spin.setRange(0, 1920)
        self.crop_width_to_spin.setValue(0)

        self.crop_height_from_spin = QSpinBox()
        self.crop_height_from_spin.setRange(0, 1080)
        self.crop_height_from_spin.setValue(0)

        self.crop_height_to_spin = QSpinBox()
        self.crop_height_to_spin.setRange(0, 1080)
        self.crop_height_to_spin.setValue(0)

        self.reset_crop_btn = QPushButton("Reset to Full Frame")
        self.reset_crop_btn.clicked.connect(self.reset_crop_settings)

        crop_layout.addRow("Original Width:", self.orig_width_label)
        crop_layout.addRow("Crop Width From:", self.crop_width_from_spin)
        crop_layout.addRow("Crop Width To:", self.crop_width_to_spin)
        crop_layout.addRow("Original Height:", self.orig_height_label)
        crop_layout.addRow("Crop Height From:", self.crop_height_from_spin)
        crop_layout.addRow("Crop Height To:", self.crop_height_to_spin)
        crop_layout.addRow("", self.reset_crop_btn)

        settings_layout.addWidget(self.crop_group)

        # Advanced Settings
        advanced_group = QGroupBox("Advanced Options")
        advanced_layout = QVBoxLayout(advanced_group)

        self.preview_only_check = QCheckBox("Generate 2-second previews only")
        self.preview_only_check.setToolTip("Creates smaller preview GIFs instead of full conversions")
        advanced_layout.addWidget(self.preview_only_check)

        settings_layout.addWidget(advanced_group)
        settings_layout.addStretch()

        splitter.addWidget(settings_widget)
        splitter.setSizes([600, 400])

        main_layout.addWidget(splitter)

        # Output Directory
        output_group = QGroupBox("Output Location")
        output_layout = QHBoxLayout(output_group)

        self.output_dir_edit = QLineEdit()
        self.output_dir_btn = QPushButton("Browse...")
        self.output_dir_btn.setFixedWidth(80)
        self.output_dir_btn.clicked.connect(self.select_output_dir)

        output_layout.addWidget(QLabel("Save to:"))
        output_layout.addWidget(self.output_dir_edit)
        output_layout.addWidget(self.output_dir_btn)

        main_layout.addWidget(output_group)

        # Progress and Convert
        progress_group = QGroupBox("Conversion Progress")
        progress_layout = QVBoxLayout(progress_group)

        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("Ready to convert")

        self.status_label = QLabel("Status: Ready")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet("font-weight: bold;")

        self.convert_btn = QPushButton("Convert Videos to GIF")
        self.convert_btn.setStyleSheet("background-color: #4CAF50; color: white; font-weight: bold;")
        self.convert_btn.setFixedHeight(40)
        self.convert_btn.clicked.connect(self.start_conversion)

        self.cancel_btn = QPushButton("Cancel Conversion")
        self.cancel_btn.setStyleSheet("background-color: #f44336; color: white; font-weight: bold;")
        self.cancel_btn.setFixedHeight(40)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self.cancel_conversion)

        btn_layout2 = QHBoxLayout()
        btn_layout2.addWidget(self.convert_btn)
        btn_layout2.addWidget(self.cancel_btn)

        progress_layout.addWidget(self.progress_bar)
        progress_layout.addWidget(self.status_label)
        progress_layout.addLayout(btn_layout2)

        main_layout.addWidget(progress_group)

        # Status bar
        self.statusBar().showMessage("Ready | FFmpeg status: Checking...")
        self.check_ffmpeg_status()

        self.setCentralWidget(central_widget)

        # Connect signals
        self.file_list.itemSelectionChanged.connect(self.update_preview_button)
        self.file_list.itemSelectionChanged.connect(self.update_video_dimensions)
        self.file_list.itemSelectionChanged.connect(self.update_crop_controls_enabled)

        # Connect crop controls
        self.crop_width_from_spin.valueChanged.connect(self.update_crop_width_to)
        self.crop_width_to_spin.valueChanged.connect(self.update_crop_width_from)
        self.crop_height_from_spin.valueChanged.connect(self.update_crop_height_to)
        self.crop_height_to_spin.valueChanged.connect(self.update_crop_height_from)
        self.crop_width_from_spin.valueChanged.connect(self.save_crop_settings)
        self.crop_width_to_spin.valueChanged.connect(self.save_crop_settings)
        self.crop_height_from_spin.valueChanged.connect(self.save_crop_settings)
        self.crop_height_to_spin.valueChanged.connect(self.save_crop_settings)

    def load_settings(self):
        """Load saved settings from QSettings"""
        # Load directories
        self.output_dir_edit.setText(self.last_output_dir)

        # Load quality settings
        self.fps_spin.setValue(self.settings.value("fps", 15, type=int))
        self.width_spin.setValue(self.settings.value("width", 480, type=int))
        self.dither_check.setChecked(self.settings.value("dither", False, type=bool))

    def save_settings(self):
        """Save current settings to QSettings"""
        # Save directories
        self.settings.setValue("last_input_dir", self.last_input_dir)
        self.settings.setValue("last_output_dir", self.last_output_dir)

        # Save quality settings
        self.settings.setValue("fps", self.fps_spin.value())
        self.settings.setValue("width", self.width_spin.value())
        self.settings.setValue("dither", self.dither_check.isChecked())

    def update_preview_button(self):
        """Enable preview button only when files are selected"""
        self.preview_btn.setEnabled(len(self.file_list.selectedItems()) > 0)

    def get_video_dimensions(self, file_path):
        """Get video dimensions using FFmpeg's ffprobe"""
        if not self.check_ffmpeg():
            self.statusBar().showMessage("FFmpeg not found! Install from ffmpeg.org", 5000)
            return None, None

        try:
            cmd = [
                'ffprobe', '-v', 'error',
                '-select_streams', 'v:0',
                '-show_entries', 'stream=width,height',
                '-of', 'csv=p=0',
                file_path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                width, height = map(int, result.stdout.strip().split(','))
                return width, height
            else:
                print(f"Error getting dimensions: {result.stderr.strip()}")
                return None, None
        except (subprocess.SubprocessError, FileNotFoundError, ValueError) as e:
            print(f"Error getting dimensions: {str(e)}")
            return None, None

    def update_video_dimensions(self):
        """Update dimensions display when video is selected"""
        selected_items = self.file_list.selectedItems()

        if len(selected_items) == 1:
            file_path = selected_items[0].text()
            filename = Path(file_path).name

            # Show loading message
            self.dim_label.setText("Loading dimensions...")

            # Use cached dimensions if available
            if filename in self.video_dimensions:
                width, height = self.video_dimensions[filename]
                self.display_dimensions(filename, width, height)
                return

            # Fetch dimensions in a separate thread to avoid UI freeze
            self.fetch_dimensions_async(file_path, filename)
        else:
            # No selection or multiple selections
            if len(selected_items) > 1:
                self.dim_label.setText(f"{len(selected_items)} videos selected")
            else:
                self.dim_label.setText("No video selected")

            # Disable crop controls
            self.crop_group.setEnabled(False)
            self.orig_width_label.setText("0")
            self.orig_height_label.setText("0")

    def fetch_dimensions_async(self, file_path, filename):
        """Fetch video dimensions in a background thread"""

        # Use threading to avoid UI freeze
        def fetch_and_update():
            try:
                width, height = self.get_video_dimensions(file_path)
                if width is not None and height is not None:
                    # Update cache
                    self.video_dimensions[filename] = (width, height)

                    # Update UI in main thread using invokeMethod
                    self.display_dimensions(filename, width, height)
                else:
                    # Show error in UI thread
                    self.dim_label.setText("Failed to get dimensions")
            except Exception as e:
                print(f"Error fetching dimensions: {e}")
                # Show error in UI thread
                self.dim_label.setText("Error loading dimensions")

        # Start the thread
        thread = Thread(target=fetch_and_update, daemon=True)
        thread.start()

    def display_dimensions(self, filename, width, height):
        """Display dimensions in the UI (call this from main thread)"""
        # Update UI in main thread
        self.dim_label.setText(f"Original Dimensions: {width} × {height} pixels")

        # Update crop controls if this video has saved crop settings
        if filename in self.crop_settings:
            x, y, w, h = self.crop_settings[filename]
            self.crop_width_from_spin.setValue(x)
            self.crop_height_from_spin.setValue(y)
            self.crop_width_to_spin.setValue(x + w)
            self.crop_height_to_spin.setValue(y + h)
        else:
            # Set default crop to full frame
            self.crop_width_from_spin.setValue(0)
            self.crop_height_from_spin.setValue(0)
            self.crop_width_to_spin.setValue(width)
            self.crop_height_to_spin.setValue(height)

        # Update max values for crop controls
        self.crop_width_from_spin.setMaximum(width - 1)
        self.crop_width_to_spin.setMaximum(width)
        self.crop_height_from_spin.setMaximum(height - 1)
        self.crop_height_to_spin.setMaximum(height)
        self.crop_width_to_spin.setMinimum(1)
        self.crop_height_to_spin.setMinimum(1)

        # Update labels
        self.orig_width_label.setText(f"{width} pixels")
        self.orig_height_label.setText(f"{height} pixels")

        # Enable crop controls
        self.crop_group.setEnabled(True)

        # Update crop controls
        self.update_crop_width_to()
        self.update_crop_height_to()

    def update_crop_controls_enabled(self):
        """Enable/disable crop controls based on selection"""
        selected_count = len(self.file_list.selectedItems())
        self.crop_group.setEnabled(selected_count == 1)

    def update_crop_controls(self):
        """Update crop controls based on output width setting"""
        if not self.crop_group.isEnabled():
            return

        selected_items = self.file_list.selectedItems()
        if not selected_items:
            return

        file_path = selected_items[0].text()
        filename = Path(file_path).name

        if filename in self.video_dimensions:
            width, height = self.video_dimensions[filename]
            # Update crop dimensions based on aspect ratio
            aspect_ratio = width / height if height > 0 else 1
            new_width = self.width_spin.value()
            new_height = int(new_width / aspect_ratio)

    def update_crop_width_to(self):
        """Ensure width 'to' is greater than 'from'"""
        if self.crop_width_to_spin.value() <= self.crop_width_from_spin.value():
            self.crop_width_to_spin.setValue(self.crop_width_from_spin.value() + 1)

    def update_crop_width_from(self):
        """Ensure width 'from' is less than 'to'"""
        if self.crop_width_from_spin.value() >= self.crop_width_to_spin.value():
            self.crop_width_from_spin.setValue(self.crop_width_to_spin.value() - 1)

    def update_crop_height_to(self):
        """Ensure height 'to' is greater than 'from'"""
        if self.crop_height_to_spin.value() <= self.crop_height_from_spin.value():
            self.crop_height_to_spin.setValue(self.crop_height_from_spin.value() + 1)

    def update_crop_height_from(self):
        """Ensure height 'from' is less than 'to'"""
        if self.crop_height_from_spin.value() >= self.crop_height_to_spin.value():
            self.crop_height_from_spin.setValue(self.crop_height_to_spin.value() - 1)

    def save_crop_settings(self):
        """Save current crop settings for the selected video"""
        selected_items = self.file_list.selectedItems()
        if not selected_items or len(selected_items) != 1:
            return

        file_path = selected_items[0].text()
        filename = Path(file_path).name

        # Calculate the crop parameters
        x = self.crop_width_from_spin.value()
        y = self.crop_height_from_spin.value()
        w = self.crop_width_to_spin.value() - x
        h = self.crop_height_to_spin.value() - y

        self.crop_settings[filename] = (x, y, w, h)

    def reset_crop_settings(self):
        """Reset crop settings to full frame"""
        selected_items = self.file_list.selectedItems()
        if not selected_items or len(selected_items) != 1:
            return

        file_path = selected_items[0].text()
        filename = Path(file_path).name

        if filename in self.video_dimensions:
            width, height = self.video_dimensions[filename]

            self.crop_width_from_spin.setValue(0)
            self.crop_height_from_spin.setValue(0)
            self.crop_width_to_spin.setValue(width)
            self.crop_height_to_spin.setValue(height)

            # Save the reset settings
            self.crop_settings[filename] = (0, 0, width, height)

    def add_files(self):
        """Open file dialog to select multiple video files"""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Video Files",
            self.last_input_dir,
            "Video Files (*.mp4 *.avi *.mov *.mkv *.flv *.wmv *.webm);;All Files (*.*)"
        )

        if files:
            # Update last directory
            self.last_input_dir = str(Path(files[0]).parent)
            self.settings.setValue("last_input_dir", self.last_input_dir)

            # Add files to list
            for file in files:
                if not self._file_already_exists(file):
                    self.file_list.addItem(file)
                    # Pre-cache dimensions for added files (async)
                    self.precache_dimensions_async(file)

    def precache_dimensions_async(self, file_path):
        """Pre-cache dimensions for added files in background"""

        def fetch_and_cache():
            try:
                width, height = self.get_video_dimensions(file_path)
                if width is not None and height is not None:
                    filename = Path(file_path).name
                    self.video_dimensions[filename] = (width, height)
            except Exception as e:
                print(f"Error pre-caching dimensions for {file_path}: {e}")

        thread = Thread(target=fetch_and_cache, daemon=True)
        thread.start()

    def _file_already_exists(self, file_path: str) -> bool:
        """Check if file is already in the list"""
        for i in range(self.file_list.count()):
            if self.file_list.item(i).text() == file_path:
                return True
        return False

    def select_output_dir(self):
        """Select output directory"""
        dir_path = QFileDialog.getExistingDirectory(
            self,
            "Select Output Directory",
            self.last_output_dir
        )

        if dir_path:
            self.last_output_dir = dir_path
            self.settings.setValue("last_output_dir", self.last_output_dir)
            self.output_dir_edit.setText(dir_path)

    def remove_selected(self):
        """Remove selected files from list"""
        for item in self.file_list.selectedItems():
            # Remove from dimensions cache and crop settings
            filename = Path(item.text()).name
            self.video_dimensions.pop(filename, None)
            self.crop_settings.pop(filename, None)
            self.file_list.takeItem(self.file_list.row(item))

        # Reset crop controls if needed
        if self.file_list.count() == 0:
            self.dim_label.setText("No video selected")
            self.crop_group.setEnabled(False)
            self.orig_width_label.setText("0")
            self.orig_height_label.setText("0")
        else:
            # Update dimensions for current selection if any
            selected = self.file_list.selectedItems()
            if selected:
                self.update_video_dimensions()

    def clear_all(self):
        """Clear all files from list"""
        self.file_list.clear()
        self.video_dimensions.clear()
        self.crop_settings.clear()
        self.dim_label.setText("No video selected")
        self.crop_group.setEnabled(False)
        self.orig_width_label.setText("0")
        self.orig_height_label.setText("0")

    @Slot()
    def start_conversion(self):
        """Start batch conversion process"""
        if self.file_list.count() == 0:
            QMessageBox.warning(self, "No Files", "Please add video files to convert.")
            return

        output_dir = self.output_dir_edit.text()
        if not os.path.exists(output_dir):
            try:
                os.makedirs(output_dir, exist_ok=True)
            except Exception as e:
                QMessageBox.warning(self, "Invalid Output",
                                    f"Could not create output directory:\n{str(e)}")
                return

        # Get file paths
        files = [self.file_list.item(i).text() for i in range(self.file_list.count())]

        # Check FFmpeg availability
        if not self.check_ffmpeg():
            QMessageBox.critical(self, "FFmpeg Error",
                                 "<b>FFmpeg not found!</b><br><br>"
                                 "Please install FFmpeg and add it to your system PATH.<br>"
                                 "Download from: <a href='https://ffmpeg.org/download.html'>https://ffmpeg.org/download.html</a>")
            return

        # Setup worker
        self.worker = FFmpegWorker(
            files=files,
            output_dir=output_dir,
            fps=self.fps_spin.value(),
            width=self.width_spin.value(),
            dither=self.dither_check.isChecked(),
            preview_only=self.preview_only_check.isChecked(),
            crop_settings=self.crop_settings
        )

        # Connect signals
        self.worker.progress.connect(self.update_progress)
        self.worker.finished.connect(self.conversion_finished)
        self.worker.error.connect(self.show_error)
        self.worker.file_completed.connect(self.file_conversion_completed)

        # Update UI
        self.convert_btn.setEnabled(False)
        self.cancel_btn.setVisible(True)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Starting conversion...")
        self.status_label.setText(f"Status: Converting {len(files)} file(s)")
        self.statusBar().showMessage(f"Converting {len(files)} files to GIF...")

        # Start conversion
        self.worker.start()

    @Slot(int, str)
    def update_progress(self, percentage: int, filename: str):
        """Update progress bar and status"""
        self.progress_bar.setValue(percentage)
        self.progress_bar.setFormat(f"Processing: {filename} ({percentage}%)")

    @Slot(str, bool)
    def file_conversion_completed(self, filename: str, success: bool):
        """Update file status in list"""
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            if Path(item.text()).name == filename:
                if success:
                    item.setForeground(Qt.GlobalColor.darkGreen)
                else:
                    item.setForeground(Qt.GlobalColor.red)
                break

    @Slot()
    def conversion_finished(self):
        """Handle conversion completion"""
        self.reset_ui()
        completed_count = sum(1 for i in range(self.file_list.count())
                              if self.file_list.item(i).foreground().color() == Qt.GlobalColor.darkGreen)

        QMessageBox.information(
            self,
            "Conversion Complete",
            f"<b>Conversion finished!</b><br><br>"
            f"Successfully converted: {completed_count}/{self.file_list.count()} files<br>"
            f"Output directory: {self.output_dir_edit.text()}"
        )

    @Slot(str)
    def show_error(self, error_msg: str):
        """Show error message"""
        QMessageBox.critical(self, "Conversion Error", error_msg)

    @Slot()
    def cancel_conversion(self):
        """Cancel ongoing conversion"""
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.status_label.setText("Status: Cancelling...")
            self.cancel_btn.setEnabled(False)
            self.statusBar().showMessage("Cancelling conversion...")

    def reset_ui(self):
        """Reset UI after conversion"""
        self.convert_btn.setEnabled(True)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Ready to convert")
        self.status_label.setText("Status: Ready")

    @staticmethod
    def check_ffmpeg() -> bool:
        """Check if FFmpeg is available"""
        try:
            # Check ffmpeg
            subprocess.run(['ffmpeg', '-version'],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,
                           timeout=5)
            # Check ffprobe
            subprocess.run(['ffprobe', '-version'],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,
                           timeout=5)
            return True
        except (subprocess.SubprocessError, FileNotFoundError):
            return False

    def check_ffmpeg_status(self):
        """Check and display FFmpeg status in status bar"""
        if self.check_ffmpeg():
            self.statusBar().showMessage("Ready | FFmpeg status: OK", 3000)
        else:
            self.statusBar().showMessage("FFmpeg not found! Install from ffmpeg.org", 5000)

    def closeEvent(self, event):
        """Save settings on close"""
        self.save_settings()

        # Stop worker if running
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(2000)  # Wait up to 2 seconds

        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")  # Consistent style across platforms

    # Set application font
    font = app.font()
    font.setPointSize(10)
    app.setFont(font)

    # Check FFmpeg on startup
    if not VideoToGifConverter.check_ffmpeg():
        QMessageBox.warning(
            None,
            "FFmpeg Missing",
            "<b>FFmpeg not found in system PATH!</b><br><br>"
            "This application requires FFmpeg to convert videos.<br>"
            "Please download and install FFmpeg from:<br>"
            "<a href='https://ffmpeg.org/download.html'>https://ffmpeg.org/download.html</a><br><br>"
            "After installation, restart this application."
        )

    window = VideoToGifConverter()
    window.show()
    sys.exit(app.exec())