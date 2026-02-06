from PySide6.QtWidgets import QApplication
import sys
from app import ExcelReaderApp

def main():
    qt_app = QApplication(sys.argv)
    app = ExcelReaderApp()
    app.run()
    sys.exit(qt_app.exec())

if __name__ == "__main__":
    main()