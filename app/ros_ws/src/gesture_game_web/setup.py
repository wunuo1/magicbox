from glob import glob
from setuptools import setup

package_name = 'gesture_game_web'

setup(
    name=package_name,
    version='0.0.1',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        ('share/' + package_name + '/launch', glob('launch/*.py')),
        ('lib/python3.10/site-packages/' + package_name + '/web', glob('gesture_game_web/web/*')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='root',
    maintainer_email='root@example.com',
    description='Gesture controlled pixel flappy bird web demo.',
    license='Apache-2.0',
    entry_points={
        'console_scripts': [
            'gesture_game_server = gesture_game_web.gesture_game_server:main',
        ],
    },
)
