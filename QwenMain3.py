import sys
import os
import subprocess
import re
import tempfile
from pathlib import Path
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                               QHBoxLayout, QPushButton, QFileDialog, QListWidget,
                               QLabel, QProgressBar, QMessageBox, QLineEdit,
                               QGroupBox, QFormLayout, QSpinBox, QCheckBox,
                               QSplitter, QFrame, QGridLayout)
from PySide6.QtCore import Qt, QSettings, QThread, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QPixmap
from PIL import Image


class FFmpegWorker(QThread):
    progress = Signal(int, str)  # progress percentage, current file
    finished = Signal()
    error = Signal(str)
    file_completed = Signal(str, bool)  # filename, success status

    def __init__(self, files, output_dir, fps=15, dither=False, preview_only=False, crop_settings=None, output_width=0):
        super().__init__()
        self.files = files
        self.output_dir = output_dir
        self.fps = fps
        self.dither = dither
        self.preview_only = preview_only
        self.crop_settings = crop_settings if crop_settings else {}  # {filename: (x, y, w, h)}
        self.output_width = output_width  # New parameter for output width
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
                parts = result.stdout.strip().split(',')
                if len(parts) == 2:
                    width, height = map(int, parts)
                    return width, height
        except (subprocess.SubprocessError, FileNotFoundError, ValueError) as e:
            print(f"Error getting dimensions: {e}")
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

        # Apply scaling if output width is specified
        if self.output_width > 0:
            filter_parts.append(f"scale={self.output_width}:-1:flags=lanczos")

        # Palette generation and usage
        palette_cmd = "split[s0][s1];[s0]palettegen"
        if self.dither:
            palette_cmd += "=reserve_transparent=on:transparency_color=ffffff"
        palette_cmd += "[p];[s1][p]paletteuse"
        if self.dither:
            palette_cmd += "=dither=bayer:bayer_scale=5:diff_mode=rectangle"

        # Combine filters
        vf_filter = ",".join(filter_parts)
        if vf_filter:
            vf_filter = f"{vf_filter},{palette_cmd}"
        else:
            vf_filter = palette_cmd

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
        self.setMinimumSize(1200, 700)

        # Settings to remember directories and preferences
        self.settings = QSettings("FFmpegGifConverter", "App")
        self.last_input_dir = self.settings.value("last_input_dir", str(Path.home()), type=str)
        self.last_output_dir = self.settings.value("last_output_dir", str(Path.home()), type=str)

        # Video dimensions cache
        self.video_dimensions = {}  # {filename: (width, height)}
        self.crop_settings = {}  # {filename: (x, y, w, h)}
        self.frame_previews = {}  # {filename: QPixmap}

        # Current selection dimensions
        self.current_width = 0
        self.current_height = 0
        self.current_file_path = None
        self.cropped_width = 0
        self.cropped_height = 0

        # Initialize UI elements
        self.file_list = None
        self.add_btn = None
        self.remove_btn = None
        self.clear_btn = None
        self.preview_btn = None
        self.fps_spin = None
        self.width_spin = None
        self.height_spin = None
        self.aspect_ratio_checkbox = None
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
        self.crop_visualizer = None
        self.crop_reset_btn = None
        self.frame_preview_label = None
        self.comparison_preview = None

        # Range-based crop controls
        self.width_from_spin = None
        self.width_to_spin = None
        self.height_from_spin = None
        self.height_to_spin = None
        self.width_label = None
        self.height_label = None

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

        # Add aspect ratio controls
        self.aspect_ratio_checkbox = QCheckBox("Maintain Aspect Ratio")
        self.aspect_ratio_checkbox.setChecked(True)
        self.aspect_ratio_checkbox.setToolTip(
            "When checked, height will be automatically calculated to maintain the aspect ratio")

        self.width_spin = QSpinBox()
        self.width_spin.setRange(0, 1920)
        self.width_spin.setValue(0)
        self.width_spin.setSuffix(" px")
        self.width_spin.valueChanged.connect(self.update_aspect_ratio)

        self.height_spin = QSpinBox()
        self.height_spin.setRange(0, 1920)
        self.height_spin.setValue(0)
        self.height_spin.setSuffix(" px")
        self.height_spin.valueChanged.connect(self.update_aspect_ratio)
        self.height_spin.setReadOnly(True)

        quality_layout.addRow("Frame Rate:", self.fps_spin)
        quality_layout.addRow(self.aspect_ratio_checkbox)
        quality_layout.addRow("Output Width:", self.width_spin)
        quality_layout.addRow("Output Height:", self.height_spin)
        quality_layout.addRow(self.dither_check)

        self.dither_check = QCheckBox("Enable Dithering (better gradients, larger files)")
        self.dither_check.setChecked(False)

        settings_layout.addWidget(quality_group)
        settings_layout.addWidget(quality_group)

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

        # Frame Preview with Comparison
        preview_group = QGroupBox("Video Frame Preview")
        preview_layout = QVBoxLayout(preview_group)

        # Create a horizontal layout for side-by-side comparison
        comparison_layout = QHBoxLayout()

        # Original frame preview
        original_frame_layout = QVBoxLayout()
        original_frame_layout.addWidget(QLabel("Original Frame"))
        self.frame_preview_label = QLabel("No video selected\n(Select a video to see first frame)")
        self.frame_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.frame_preview_label.setStyleSheet("background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")
        self.frame_preview_label.setWordWrap(True)
        original_frame_layout.addWidget(self.frame_preview_label)

        # Cropped frame preview
        cropped_frame_layout = QVBoxLayout()
        cropped_frame_layout.addWidget(QLabel("Cropped Frame"))
        self.comparison_preview = QLabel("No crop selected\n(Select a video to see preview)")
        self.comparison_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.comparison_preview.setStyleSheet("background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")
        self.comparison_preview.setWordWrap(True)
        cropped_frame_layout.addWidget(self.comparison_preview)

        comparison_layout.addLayout(original_frame_layout)
        comparison_layout.addLayout(cropped_frame_layout)

        preview_layout.addLayout(comparison_layout)
        settings_layout.addWidget(preview_group)

        # Cropping Controls with Visualizer
        self.crop_group = QGroupBox("Crop Settings (Single Selection Only)")
        self.crop_group.setEnabled(False)
        crop_layout = QVBoxLayout(self.crop_group)

        # Add coordinate system explanation
        coord_explanation = QLabel("Coordinate system: (0,0) is top-left corner. X increases right, Y increases down.")
        coord_explanation.setStyleSheet("color: #999;")
        coord_explanation.setWordWrap(True)
        crop_layout.addWidget(coord_explanation)

        # Dimensions display for crop
        dims_layout = QGridLayout()
        dims_layout.addWidget(QLabel("Original Width:"), 0, 0)
        self.width_label = QLabel("0 pixels")
        dims_layout.addWidget(self.width_label, 0, 1)
        dims_layout.addWidget(QLabel("Original Height:"), 1, 0)
        self.height_label = QLabel("0 pixels")
        dims_layout.addWidget(self.height_label, 1, 1)
        crop_layout.addLayout(dims_layout)

        # Range-based crop controls
        range_layout = QGridLayout()

        # Width controls
        range_layout.addWidget(QLabel("Width From:"), 0, 0)
        self.width_from_spin = QSpinBox()
        self.width_from_spin.setRange(0, 1920)
        self.width_from_spin.setValue(0)
        self.width_from_spin.setKeyboardTracking(False)  # Allow direct keyboard entry
        range_layout.addWidget(self.width_from_spin, 0, 1)

        range_layout.addWidget(QLabel("Width To:"), 1, 0)
        self.width_to_spin = QSpinBox()
        self.width_to_spin.setRange(0, 1920)
        self.width_to_spin.setValue(0)
        self.width_to_spin.setKeyboardTracking(False)  # Allow direct keyboard entry
        range_layout.addWidget(self.width_to_spin, 1, 1)

        # Height controls
        range_layout.addWidget(QLabel("Height From:"), 2, 0)
        self.height_from_spin = QSpinBox()
        self.height_from_spin.setRange(0, 1080)
        self.height_from_spin.setValue(0)
        self.height_from_spin.setKeyboardTracking(False)  # Allow direct keyboard entry
        range_layout.addWidget(self.height_from_spin, 2, 1)

        range_layout.addWidget(QLabel("Height To:"), 3, 0)
        self.height_to_spin = QSpinBox()
        self.height_to_spin.setRange(0, 1080)
        self.height_to_spin.setValue(0)
        self.height_to_spin.setKeyboardTracking(False)  # Allow direct keyboard entry
        range_layout.addWidget(self.height_to_spin, 3, 1)

        crop_layout.addLayout(range_layout)

        # Visual crop preview
        visual_frame = QFrame()
        visual_frame.setFrameStyle(QFrame.Shape.StyledPanel | QFrame.Shadow.Sunken)
        visual_layout = QVBoxLayout(visual_frame)

        self.crop_visualizer = QLabel("Crop Preview Area\n(Select a video to see preview)")
        self.crop_visualizer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.crop_visualizer.setStyleSheet(
            "color: black; background-color: #f0f0f0; border: 1px solid #ccc; min-height: 100px;")
        self.crop_visualizer.setWordWrap(True)
        visual_layout.addWidget(self.crop_visualizer)

        crop_layout.addWidget(visual_frame)

        # Reset button
        self.crop_reset_btn = QPushButton("Reset to Full Frame")
        self.crop_reset_btn.clicked.connect(self.reset_crop_settings)
        crop_layout.addWidget(self.crop_reset_btn)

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
        splitter.setSizes([600, 600])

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

        # Connect crop controls with validation
        self.width_from_spin.valueChanged.connect(self.validate_width_range)
        self.width_to_spin.valueChanged.connect(self.validate_width_range)
        self.height_from_spin.valueChanged.connect(self.validate_height_range)
        self.height_to_spin.valueChanged.connect(self.validate_height_range)

        # Connect crop controls to save settings
        self.width_from_spin.valueChanged.connect(self.update_crop_visualization)
        self.width_to_spin.valueChanged.connect(self.update_crop_visualization)
        self.height_from_spin.valueChanged.connect(self.update_crop_visualization)
        self.height_to_spin.valueChanged.connect(self.update_crop_visualization)
        self.width_from_spin.valueChanged.connect(self.save_crop_settings)
        self.width_to_spin.valueChanged.connect(self.save_crop_settings)
        self.height_from_spin.valueChanged.connect(self.save_crop_settings)
        self.height_to_spin.valueChanged.connect(self.save_crop_settings)

    def load_settings(self):
        """Load saved settings from QSettings"""
        # Load directories
        self.output_dir_edit.setText(self.last_output_dir)

        # Load quality settings
        self.fps_spin.setValue(self.settings.value("fps", 15, type=int))
        self.width_spin.setValue(self.settings.value("output_width", 480, type=int))
        self.aspect_ratio_checkbox.setChecked(self.settings.value("keep_aspect_ratio", True, type=bool))
        self.dither_check.setChecked(self.settings.value("dither", False, type=bool))

    def save_settings(self):
        """Save current settings to QSettings"""
        # Save directories
        self.settings.setValue("last_input_dir", self.last_input_dir)
        self.settings.setValue("last_output_dir", self.last_output_dir)

        # Save quality settings
        self.settings.setValue("fps", self.fps_spin.value())
        self.settings.setValue("output_width", self.width_spin.value())
        self.settings.setValue("keep_aspect_ratio", self.aspect_ratio_checkbox.isChecked())
        self.settings.setValue("dither", self.dither_check.isChecked())

    def update_preview_button(self):
        """Enable preview button only when files are selected"""
        self.preview_btn.setEnabled(len(self.file_list.selectedItems()) > 0)

    def get_video_dimensions(self, file_path):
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
                parts = result.stdout.strip().split(',')
                if len(parts) == 2:
                    width, height = map(int, parts)
                    return width, height
        except (subprocess.SubprocessError, FileNotFoundError, ValueError) as e:
            print(f"Error getting dimensions: {e}")
        return None, None

    def extract_first_frame(self, file_path, preview_size=(400, 300)):
        """Extract first frame from video using FFmpeg and return as QPixmap"""
        try:
            # Create temp file for the frame
            temp_dir = tempfile.gettempdir()
            temp_file = os.path.join(temp_dir, f"frame_preview_{os.getpid()}.png")

            # Extract first frame
            cmd = [
                'ffmpeg', '-y', '-i', file_path,
                '-vframes', '1',
                '-vf', f'scale={preview_size[0]}:-1',  # Scale width, maintain aspect ratio
                temp_file
            ]

            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)

            if result.returncode == 0 and os.path.exists(temp_file):
                # Load the image and get dimensions
                with Image.open(temp_file) as img:
                    actual_width, actual_height = img.size

                # Create QPixmap from the file
                pixmap = QPixmap(temp_file)

                # Clean up temp file
                os.remove(temp_file)

                return pixmap, actual_width, actual_height
        except Exception as e:
            print(f"Error extracting first frame: {e}")

        return None, None, None

    def update_video_dimensions(self):
        """Update dimensions display when video is selected"""
        selected_items = self.file_list.selectedItems()

        if len(selected_items) == 1:
            file_path = selected_items[0].text()
            filename = Path(file_path).name
            self.current_file_path = file_path

            # Try to get dimensions first
            width, height = self.get_video_dimensions(file_path)

            # If dimensions not available, try to extract first frame
            if width is None or height is None:
                self.statusBar().showMessage("Getting video dimensions...", 2000)
                pixmap, frame_width, frame_height = self.extract_first_frame(file_path)

                if pixmap and frame_width and frame_height:
                    width, height = frame_width, frame_height
                    self.frame_previews[filename] = pixmap
                    self.frame_preview_label.setPixmap(pixmap.scaled(400, 300, Qt.AspectRatioMode.KeepAspectRatio))
                    self.frame_preview_label.setText("")
                else:
                    self.frame_preview_label.setText("Error loading preview\nCheck if FFmpeg is installed")
                    self.frame_preview_label.setStyleSheet(
                        "background-color: #f8d7da; border: 1px solid #f5c6cb; min-height: 200px;")

            if width is None or height is None:
                self.dim_label.setText("Could not determine dimensions")
                self.crop_group.setEnabled(False)
                return

            # Update cache
            self.video_dimensions[filename] = (width, height)
            self.current_width = width
            self.current_height = height

            # Update UI
            self.dim_label.setText(f"Original Dimensions: {width} × {height} pixels")
            self.width_label.setText(f"{width} pixels")
            self.height_label.setText(f"{height} pixels")

            # Update crop controls if this video has saved crop settings
            if filename in self.crop_settings:
                x, y, w, h = self.crop_settings[filename]
                self.width_from_spin.setValue(x)
                self.height_from_spin.setValue(y)
                self.width_to_spin.setValue(x + w)
                self.height_to_spin.setValue(y + h)
            else:
                # Set default crop to full frame
                self.width_from_spin.setValue(0)
                self.height_from_spin.setValue(0)
                self.width_to_spin.setValue(width)
                self.height_to_spin.setValue(height)

            # Update spinbox ranges
            self.width_from_spin.setMaximum(width)
            self.width_to_spin.setMaximum(width)
            self.height_from_spin.setMaximum(height)
            self.height_to_spin.setMaximum(height)

            # Ensure valid ranges
            self.validate_width_range()
            self.validate_height_range()

            # Update visualization
            self.update_crop_visualization()

            # Update frame previews
            self.update_frame_previews()

            # Update aspect ratio
            self.update_aspect_ratio()

            return

        # No selection or multiple selections
        self.dim_label.setText("Select a single video to see dimensions")
        self.width_label.setText("0 pixels")
        self.height_label.setText("0 pixels")
        self.crop_group.setEnabled(False)
        self.frame_preview_label.setText("No video selected\n(Select a video to see first frame)")
        self.frame_preview_label.setStyleSheet("background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")
        self.comparison_preview.setText("No crop selected\n(Select a video to see preview)")
        self.comparison_preview.setStyleSheet("background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")

    def update_frame_previews(self):
        """Update both original and cropped frame previews"""
        if not self.current_file_path:
            return

        # Update original frame preview
        pixmap, _, _ = self.extract_first_frame(self.current_file_path, (400, 300))
        if pixmap:
            self.frame_preview_label.setPixmap(pixmap.scaled(400, 300, Qt.AspectRatioMode.KeepAspectRatio))
            self.frame_preview_label.setText("")
        else:
            self.frame_preview_label.setText("Error loading original frame")
            self.frame_preview_label.setStyleSheet(
                "background-color: #f8d7da; border: 1px solid #f5c6cb; min-height: 200px;")

        # Update cropped frame preview
        if self.width_to_spin.value() > self.width_from_spin.value() and self.height_to_spin.value() > self.height_from_spin.value():
            # Create a temporary file for the cropped frame
            try:
                temp_dir = tempfile.gettempdir()
                temp_file = os.path.join(temp_dir, f"cropped_preview_{os.getpid()}.png")

                # Extract the cropped frame
                cmd = [
                    'ffmpeg', '-y', '-i', self.current_file_path,
                    '-vframes', '1',
                    '-vf',
                    f'crop={self.width_to_spin.value() - self.width_from_spin.value()}:{self.height_to_spin.value() - self.height_from_spin.value()}:{self.width_from_spin.value()}:{self.height_from_spin.value()}',
                    temp_file
                ]

                result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)

                if result.returncode == 0 and os.path.exists(temp_file):
                    # Create QPixmap from the file
                    cropped_pixmap = QPixmap(temp_file)

                    # Clean up temp file
                    os.remove(temp_file)

                    self.comparison_preview.setPixmap(
                        cropped_pixmap.scaled(400, 300, Qt.AspectRatioMode.KeepAspectRatio))
                    self.comparison_preview.setText("")
                else:
                    self.comparison_preview.setText("Error loading cropped frame\nCheck if crop settings are valid")
                    self.comparison_preview.setStyleSheet(
                        "background-color: #f8d7da; border: 1px solid #f5c6cb; min-height: 200px;")
            except Exception as e:
                self.comparison_preview.setText(f"Error: {str(e)}")
                self.comparison_preview.setStyleSheet(
                    "background-color: #f8d7da; border: 1px solid #f5c6cb; min-height: 200px;")
        else:
            self.comparison_preview.setText("Invalid crop settings")
            self.comparison_preview.setStyleSheet(
                "background-color: #f8d7da; border: 1px solid #f5c6cb; min-height: 200px;")

    def update_crop_controls_enabled(self):
        """Enable/disable crop controls based on selection"""
        selected_count = len(self.file_list.selectedItems())
        self.crop_group.setEnabled(selected_count == 1)

        if selected_count != 1:
            self.crop_visualizer.setText("Crop Preview Area\n(Select a single video to see preview)")
            self.current_file_path = None

    def validate_width_range(self):
        """Ensure width 'to' is always greater than 'from'"""
        if self.width_to_spin.value() <= self.width_from_spin.value():
            self.width_to_spin.setValue(self.width_from_spin.value() + 1)

        # Ensure we don't go out of bounds
        if self.width_from_spin.value() >= self.current_width:
            self.width_from_spin.setValue(self.current_width - 1)
        if self.width_to_spin.value() > self.current_width:
            self.width_to_spin.setValue(self.current_width)

        # Update frame previews when crop changes
        if self.current_file_path:
            self.update_frame_previews()

    def validate_height_range(self):
        """Ensure height 'to' is always greater than 'from'"""
        if self.height_to_spin.value() <= self.height_from_spin.value():
            self.height_to_spin.setValue(self.height_from_spin.value() + 1)

        # Ensure we don't go out of bounds
        if self.height_from_spin.value() >= self.current_height:
            self.height_from_spin.setValue(self.current_height - 1)
        if self.height_to_spin.value() > self.current_height:
            self.height_to_spin.setValue(self.current_height)

        # Update frame previews when crop changes
        if self.current_file_path:
            self.update_frame_previews()

    def update_crop_visualization(self):
        """Update the crop visualization display"""
        if not self.crop_group.isEnabled():
            return

        w_from = self.width_from_spin.value()
        w_to = self.width_to_spin.value()
        h_from = self.height_from_spin.value()
        h_to = self.height_to_spin.value()

        crop_width = w_to - w_from
        crop_height = h_to - h_from

        # Calculate what percentage of the original this crop represents
        width_pct = (crop_width / self.current_width * 100) if self.current_width > 0 else 0
        height_pct = (crop_height / self.current_height * 100) if self.current_height > 0 else 0

        # Create visualization text
        visual_text = f"Crop Selection:\n"
        visual_text += f"From ({w_from}, {h_from}) to ({w_to}, {h_to})\n"
        visual_text += f"Dimensions: {crop_width}×{crop_height} pixels\n"
        visual_text += f"Coverage: {width_pct:.1f}% width, {height_pct:.1f}% height"

        self.crop_visualizer.setText(visual_text)

        # Update background color based on crop size
        if crop_width > 0 and crop_height > 0:
            coverage = (crop_width * crop_height) / (self.current_width * self.current_height)
            if coverage > 0.7:
                self.crop_visualizer.setStyleSheet(
                    "color: black; background-color: #d4edda; border: 1px solid #c3e6cb; min-height: 100px;")
            elif coverage > 0.3:
                self.crop_visualizer.setStyleSheet(
                    "color: black; background-color: #d1ecf1; border: 1px solid #bee5eb; min-height: 100px;")
            else:
                self.crop_visualizer.setStyleSheet(
                    "color: black; background-color: #fff3cd; border: 1px solid #ffeaa7; min-height: 100px;")
        else:
            self.crop_visualizer.setStyleSheet(
                "color: black; background-color: #f8d7da; border: 1px solid #f5c6cb; min-height: 100px;")

    def save_crop_settings(self):
        """Save current crop settings for the selected video"""
        selected_items = self.file_list.selectedItems()
        if not selected_items or len(selected_items) != 1:
            return

        file_path = selected_items[0].text()
        filename = Path(file_path).name

        # Calculate the crop parameters
        x = self.width_from_spin.value()
        y = self.height_from_spin.value()
        w = self.width_to_spin.value() - x
        h = self.height_to_spin.value() - y

        # Only save if we have valid dimensions
        if w > 0 and h > 0:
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

            self.width_from_spin.setValue(0)
            self.height_from_spin.setValue(0)
            self.width_to_spin.setValue(width)
            self.height_to_spin.setValue(height)

            # Update visualization
            self.update_crop_visualization()

            # Save the reset settings
            self.crop_settings[filename] = (0, 0, width, height)

            # Update frame previews
            self.update_frame_previews()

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
                    # Pre-cache dimensions for added files
                    filename = Path(file).name
                    width, height = self.get_video_dimensions(file)
                    if width and height:
                        self.video_dimensions[filename] = (width, height)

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
            self.frame_previews.pop(filename, None)
            self.file_list.takeItem(self.file_list.row(item))

        # Reset crop controls if needed
        if self.file_list.count() == 0:
            self.dim_label.setText("No video selected")
            self.crop_group.setEnabled(False)
            self.frame_preview_label.setText("No video selected\n(Select a video to see first frame)")
            self.frame_preview_label.setStyleSheet(
                "background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")
            self.comparison_preview.setText("No crop selected\n(Select a video to see preview)")
            self.comparison_preview.setStyleSheet(
                "background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")

    def clear_all(self):
        """Clear all files from list"""
        self.file_list.clear()
        self.video_dimensions.clear()
        self.crop_settings.clear()
        self.frame_previews.clear()
        self.dim_label.setText("No video selected")
        self.crop_group.setEnabled(False)
        self.frame_preview_label.setText("No video selected\n(Select a video to see first frame)")
        self.frame_preview_label.setStyleSheet("background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")
        self.comparison_preview.setText("No crop selected\n(Select a video to see preview)")
        self.comparison_preview.setStyleSheet("background-color: #f0f0f0; border: 1px solid #ccc; min-height: 200px;")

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
            output_width=self.width_spin.value(),  # Pass output width to worker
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

    @Slot()
    def update_aspect_ratio(self):
        """Update aspect ratio based on crop settings and user input"""
        # Only update if aspect ratio checkbox is checked
        if not self.aspect_ratio_checkbox.isChecked():
            return

        # Calculate the cropped dimensions
        self.cropped_width = self.width_to_spin.value() - self.width_from_spin.value()
        self.cropped_height = self.height_to_spin.value() - self.height_from_spin.value()

        # If either dimension is zero, reset height to zero
        if self.cropped_width <= 0 or self.cropped_height <= 0:
            self.height_spin.setValue(0)
            return

        # Calculate aspect ratio
        aspect_ratio = self.cropped_height / self.cropped_width

        # Update height based on width
        output_width = self.width_spin.value()
        if output_width > 0:
            output_height = int(output_width * aspect_ratio)
            self.height_spin.setValue(output_height)
        else:
            self.height_spin.setValue(0)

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